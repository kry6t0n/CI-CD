"""Opt-in real-application laptop checks; private workspaces stay outside Git."""
import argparse
import contextlib
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from uuid import uuid4

from deploykit import Pilot, tree_digest, write_json

ROOT = Path(__file__).resolve().parent

def request(base, path='/', data=None, headers=None, timeout=30):
    port = int(base.rsplit(':',1)[1])
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    payload = json.dumps(data).encode() if data is not None else None
    conn.request('POST' if data is not None else 'GET', path, payload,
                 {'Content-Type':'application/json', **(headers or {})})
    response = conn.getresponse();body = response.read();status = response.status
    response_headers = dict(response.getheaders());conn.close()
    try: body = json.loads(body)
    except (ValueError, UnicodeDecodeError): pass
    return status, body, response_headers

def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));return sock.getsockname()[1]

def copy_source(source, target, packaged=False):
    def ignore(folder, names):
        return [n for n in names if n.startswith('.env') or n in
                ('.git','__pycache__') or n.endswith(('.log','.pyc','.sqlite3','.dump')) or
                ((not packaged or Path(folder)==source) and n in
                 ('backups','temp','temp_kp','logs','data','storage','state','output','audio','settings.json'))]
    shutil.copytree(source, target, ignore=ignore)

class RealProject:
    def __init__(self, kind, sources):
        self.kind = kind;self.sources = sources
        self.test_db_port=os.environ.get('DEPLOY_TEST_DB_PORT','55438')
        if self.test_db_port not in ('55438','65438'):raise ValueError('Unsupported disposable database port')
        self.root = ROOT / '.local' / (kind + '-' + uuid4().hex)
        self.root.mkdir(parents=True)
        for name in ('data','shared','releases/old','incoming/new','runs','outbox','backups'):
            (self.root / name).mkdir(parents=True,exist_ok=True)
        (self.root / '.deploykit-test-only').write_text('isolated real application test')
        write_json(self.root / 'current.json', {'release':'old'})
        self.instances = {};self.logs = [];self.http_servers=[]
        self.active = 'old';self.paused = False;self.notifications=[];self.failure = None
        self.operation_lock = threading.RLock()
        self.database_override='novotent_test'
        self.prepare()

    def prepare(self):
        self.runtime = self.root / 'application'
        if self.kind == 'designer':
            source = self.sources / 'easy_designer_easy'
            copy_source(source / '.next/standalone', self.runtime, packaged=True)
            # Do not bring camera preferences or job data from the developer build.
            config = self.runtime / 'config';config.mkdir(exist_ok=True)
            write_json(config / 'custom-camera-views.json', {})
            if (source / '.next/static').exists():
                shutil.copytree(source / '.next/static', self.runtime / '.next/static', dirs_exist_ok=True)
        elif self.kind == 'transcriber':
            source = self.sources / 'transcribator-audio-pc_screen/screen/server'
            copy_source(source, self.runtime / 'screen/server')
        else:
            source = self.sources / 'novotentxslx'
            copy_source(source / 'backend', self.runtime / 'backend')
            if self.test_db_port != '55438':
                fixture=self.runtime/'backend/tests/integration/test_api_postgres.py'
                fixture.write_text(fixture.read_text(encoding='utf-8').replace("'55438'",repr(self.test_db_port)),encoding='utf-8')
        # Back up executable application files, not merely a pointer to a checkout.
        # Node dependencies are an immutable local cache, like the Python environment.
        for name in ('releases/old','incoming/new'):
            payload=self.root/name/'application'
            shutil.copytree(self.runtime,payload,ignore=lambda folder,names:[n for n in names if n=='node_modules'])
            digest=hashlib.sha256(json.dumps(tree_digest(payload),sort_keys=True).encode()).hexdigest()
            write_json(self.root / name / 'application.json', {'project':self.kind,'sha256':digest})

    def start(self, release, data):
        if release in self.instances and self.instances[release]['process'].poll() is None:
            return
        port = free_port();base = 'http://127.0.0.1:' + str(port)
        env = {k:v for k,v in os.environ.items() if k.upper() in
               ('PATH','SYSTEMROOT','WINDIR','TEMP','TMP','HOME','USERPROFILE','APPDATA','LOCALAPPDATA','HOMEDRIVE','HOMEPATH')}
        env.update(DEPLOY_ENV='test', PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')
        data = Path(data);data.mkdir(exist_ok=True,parents=True)
        if data.resolve() != (self.root/'data').resolve():
            for backup in data.rglob('*.backup'):
                original=backup.with_suffix('')
                if original.suffix in ('.db','.sqlite','.sqlite3'):
                    shutil.copy2(backup,original)
                    for suffix in ('-wal','-shm'):
                        stale=Path(str(original)+suffix)
                        if stale.exists():stale.unlink()
        home=data/'home';home.mkdir(exist_ok=True)
        # Office COM needs the real Windows profile; application data stays isolated.
        env.update(HOME=str(home),MPLCONFIGDIR=str(home/'matplotlib'))
        if self.kind == 'designer':
            runtime = self.root/'releases'/release/'application'
            config=data/'config';config.mkdir(exist_ok=True)
            camera=config/'custom-camera-views.json'
            if not camera.exists():write_json(camera,{})
            runtime_camera=runtime/'config/custom-camera-views.json'
            if runtime_camera.exists():runtime_camera.unlink()
            os.link(camera,runtime_camera)
            env.update(PORT=str(port),HOSTNAME='127.0.0.1',NEXT_TELEMETRY_DISABLED='1',
                       ENHANCEMENT_DATA_DIR=str(data / 'enhancements'),NODE_PATH=str(self.runtime/'node_modules'))
            command = [shutil.which('node'), str(runtime / 'server.js')]
        else:
            runtime = self.root/'releases'/release/'application'
            env.update(STORAGE_ROOT=str(data / 'storage'),STATE_ROOT=str(data / 'state'),
                       ADMIN_USERNAME='test-admin', ADMIN_PASSWORD='synthetic-test-password',
                       SESSION_SECRET='synthetic-session-secret-for-local-test',
                       AGENT_TOKEN='synthetic-agent-token-for-local-test',
                       INTERNAL_TOKEN='synthetic-internal-token-for-local-test',
                       COMBINED_AUDIO_DIR=str(data / 'combined'),COMBINED_AUDIO_SOURCE_DIR=str(data / 'audio'),
                       CALL_TIMEZONE='Europe/Moscow')
            if self.kind == 'novotent':
                for prefix in ('DB_PRIMARY','DB_BACKUP'):
                    env.update({prefix+'_HOST':'127.0.0.1',prefix+'_PORT':self.test_db_port,prefix+'_NAME':self.database_override,
                                prefix+'_USER':'novotent_test',prefix+'_PASSWORD':'test-only-password'})
                env.update(NOVOTENT_TEST_DB_HOST='127.0.0.1',NOVOTENT_TEST_DB_PORT=self.test_db_port,DEPLOY_TEST_DB_PORT=self.test_db_port,
                           AUTH_SESSION_SECRET='integration-test-session-secret-32bytes',AUTH_REQUIRE_SIGNED_SESSIONS='true',
                           AUTH_PASSWORD_ADMIN='synthetic-test-password',SMTP_NOTIFIER_ENABLED='0',
                           HANGAR_CHAT_MAIL_MODE='dry_run',HANGAR_CHAT_ENABLED='1',HANGAR_CHAT_DB=str(data / 'chat.sqlite3'),
                           PRIMARY_HOST=base,BACKUP_HOST=base,FLASK_HOST='127.0.0.1',FLASK_PORT=str(port))
            command=[sys.executable,str(ROOT/'real_runtime.py'),self.kind,str(runtime),str(port)]
        log=(self.root / 'runs' / (release+'.log')).open('ab');self.logs.append(log)
        process=subprocess.Popen(command,cwd=runtime,env=env,stdout=log,stderr=log,
                                 creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.instances[release]={'process':process,'base':base,'runtime':runtime,'data':data}
        for _ in range(120):
            if process.poll() is not None: raise RuntimeError('Application exited: '+self.kind)
            try:
                status,_,_=request(base,self.ready_path(),self.ready_data())
                if status==200:return
            except OSError:pass
            time.sleep(.25)
        raise RuntimeError('Application startup timeout: '+self.kind)

    def stop(self, release):
        instance=self.instances.get(release)
        if instance and instance['process'].poll() is None:
            instance['process'].terminate()
            try:instance['process'].wait(timeout=10)
            except subprocess.TimeoutExpired:instance['process'].kill();instance['process'].wait(timeout=5)

    def ready_path(self):
        return '/api/camera-views/load' if self.kind=='designer' else '/auth/login' if self.kind=='novotent' else '/health'

    def ready_data(self):
        return {'username':'admin','password':'synthetic-test-password'} if self.kind=='novotent' else None

    def health(self, release):
        instance=self.instances[release]
        assert instance['process'].poll() is None, 'Application process not running'
        status,body,_=request(instance['base'],self.ready_path(),self.ready_data())
        assert status==200,(self.kind,status)
        if self.kind=='designer':assert body['status']=='success'
        if self.kind=='novotent':assert body['success'] and body['user']['access_token']

    def serve(self, handler):
        server=ThreadingHTTPServer(('127.0.0.1',0),handler)
        server.daemon_threads=True
        threading.Thread(target=server.serve_forever,daemon=True).start();self.http_servers.append(server)
        return 'http://127.0.0.1:'+str(server.server_port)

    def setup_controller(self):
        owner=self
        class Gateway(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def forward(self):
                if owner.paused and self.command!='GET':
                    self.send_response(503);self.end_headers();return
                try:
                    instance=owner.instances[owner.active]
                    connection=http.client.HTTPConnection('127.0.0.1',int(instance['base'].rsplit(':',1)[1]),timeout=30)
                    body=self.rfile.read(int(self.headers.get('Content-Length',0))) or None
                    headers={k:v for k,v in self.headers.items() if k.lower() not in ('host','connection','content-length')}
                    connection.request(self.command,self.path,body,headers)
                    response=connection.getresponse();content=response.read()
                    self.send_response(response.status)
                    for key,value in response.getheaders():
                        if key.lower() not in ('connection','transfer-encoding','content-length'):self.send_header(key,value)
                    self.send_header('X-Deployment-Release',owner.active)
                    self.send_header('Content-Length',str(len(content)));self.end_headers();self.wfile.write(content)
                    connection.close()
                except Exception:
                    self.send_response(502);self.end_headers()
            do_GET=forward
            do_POST=forward
        self.gateway=self.serve(Gateway)

        class Control(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                value=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                try:
                    if self.path=='/notify':owner.notifications.append(value)
                    else:
                        with owner.operation_lock:
                            owner.hook(value['hook'],Path(value['release']).name,Path(value['data']))
                    code=200
                except Exception as error:
                    with (owner.root/'runs/controller-errors.log').open('a',encoding='utf-8') as stream:stream.write(repr(error)+'\n')
                    code=503
                self.send_response(code);self.send_header('Content-Type','application/json');self.end_headers()
                self.wfile.write(json.dumps({'accepted':code==200}).encode())
        control=self.serve(Control)
        hooks=('quiesce','export_data','verify_backup','start_candidate','candidate_check','switch','post_check','resume','stop_candidate','rollback','previous_check')
        config={'project':self.kind,'environment':'test','hook_timeout':300,'control_timeout':240,'control_url':control,
                'notification_url':control+'/notify','hooks':{name:[sys.executable,str(ROOT/'pilot_fixture.py'),name] for name in hooks}}
        write_json(self.root/'project.json',config)

    def hook(self, name, release, data):
        if name=='quiesce':self.paused=True
        elif name=='resume':self.paused=False
        elif name=='start_candidate':self.start(release,data)
        elif name in ('candidate_check','post_check','previous_check'):
            if name=='post_check' and self.failure=='post_check':self.stop(release)
            self.health(release)
        elif name=='stop_candidate':self.stop(release)
        elif name=='switch':
            # Candidate was checked on a data copy; reconnect to live test data.
            self.stop(release);self.start(release,data);self.active=release
        elif name=='rollback':self.active=release;self.health(release)
        elif name=='export_data':self.export(data)
        elif name=='verify_backup':self.verify(data)

    def export(self, data):
        if self.kind=='novotent':
            with (data/'postgres.dump').open('wb') as stream:
                subprocess.run(['docker','exec','novotent-integration-postgres-test-1','pg_dump','-U','novotent_test','-d','novotent_test','-Fc'],stdout=stream,check=True,timeout=30)
        for database in [p for p in data.rglob('*') if p.suffix in ('.db','.sqlite','.sqlite3')]:
            target=database.with_suffix(database.suffix+'.backup')
            with contextlib.closing(sqlite3.connect(database)) as source,contextlib.closing(sqlite3.connect(target)) as destination:source.backup(destination)

    def seed(self):
        self.marker='Synthetic deployment '+uuid4().hex[:8]
        if self.kind=='designer':
            self.camera_x=11
            self.save_camera()
        elif self.kind=='transcriber':
            status,_,headers=request(self.gateway,'/api/admin/login',{'username':'test-admin','password':'synthetic-test-password'})
            assert status==200,('screen login',status)
            self.cookie=headers['Set-Cookie'].split(';')[0]
            with contextlib.closing(sqlite3.connect(self.root/'data/state/state.db')) as db:
                self.audit_min=db.execute('SELECT COUNT(*) FROM admin_audit').fetchone()[0]
            assert self.audit_min>0
        else:
            status,body,_=request(self.gateway,'/auth/login',self.ready_data())
            assert status==200
            self.auth={'Authorization':'Bearer '+body['user']['access_token']}
            ids=(set(range(136))-{75,105,106,107,108,109})|{150,151,152}
            fields={}
            for i in ids:
                fields.update({f'id{i}':str(i) if i else None,f'detail{i}':'Synthetic',f'description{i}':'',f'note{i}':None,f'comment{i}':None})
            fields.update(description0='Synthetic region',description1='Synthetic city',description3='B',
                          description4='60',description5='24',description6='4',description8='Холодный')
            from datetime import datetime
            self.sales={'mode':'draft','versionName':self.marker,'recordId':None,'salesFields':fields,
                        'createdAt':datetime.now().astimezone().isoformat()}
            status,result,_=request(self.gateway,'/api/sales-save',self.sales,self.auth)
            assert status==200,('sales save',status)
            self.sales['recordId']=result['recordId']
            status,room,_=request(self.gateway,'/api/hangar-chat/rooms',{'hangar':self.marker,'members':['admin','sales']},self.auth)
            assert status in (200,201),('chat create',status)
            self.room=room['id']
            status,_,_=request(self.gateway,'/api/hangar-chat/rooms/'+self.room+'/messages',{'text':'Synthetic deployment message','nonce':uuid4().hex},self.auth)
            assert status==201,('chat message',status)
            self.excel_version=self.marker+' Excel'
            status,calculated,_=request(self.gateway,'/update-norms-b',{
                'version_name':self.excel_version,'values':{'0':60,'1':24,'2':4,'21':'1,2','22':'3,7'}},self.auth,timeout=180)
            assert status==200 and calculated.get('success') and calculated.get('results'),('native Excel',status)

    def save_camera(self):
        status,body,_=request(self.gateway,'/api/camera-views/save',{
            'viewId':'front','position':{'x':self.camera_x,'y':12,'z':13},
            'target':{'x':0,'y':0,'z':0},'savedForGeometry':{'width':24,'length':60,'sidewallHeight':4}})
        assert status==200,('camera save',status)

    def business_check(self):
        if self.kind=='designer':
            status,body,_=request(self.gateway,'/api/camera-views/load?width=24&length=60&sidewallHeight=4')
            assert status==200
            assert body['views']['front']['position']['x']==self.camera_x, 'Camera settings were not preserved'
            status,body,_=request(self.gateway,'/api/geometry/preview',{'geometry':{'width':24,'length':60,'height':8,'sidewallHeight':4}})
            assert status==200 and body['status']=='success',('geometry preview',status)
            assert body['data']['metadata']['vertexCount']>0
            assert request(self.gateway,'/')[0]==200
        elif self.kind=='transcriber':
            status,body,_=request(self.gateway,'/api/admin/accounts',headers={'Cookie':self.cookie})
            assert status==200 and isinstance(body,dict),('screen settings',status)
            with contextlib.closing(sqlite3.connect(self.root/'data/state/state.db')) as db:
                assert db.execute('SELECT COUNT(*) FROM admin_audit').fetchone()[0]>=self.audit_min
        else:
            status,body,_=request(self.gateway,'/api/department-versions',{'source':'tzv5_data'},self.auth)
            assert status==200,('sales read',status)
            row=next(row for row in body['data'] if row['data']==self.marker)
            assert row['description4']==self.sales['salesFields']['description4']
            status,body,_=request(self.gateway,'/api/hangar-chat/rooms/'+self.room,headers=self.auth)
            assert status==200 and body['messages'][0]['body']=='Synthetic deployment message'
            from urllib.parse import quote
            status,body,_=request(self.gateway,'/get-norms-b/'+quote(self.excel_version),headers=self.auth)
            assert status==200 and body.get('success'),('saved native Excel result',status)

    def change_after_switch(self):
        if self.kind=='designer':
            self.camera_x=21;self.save_camera()
        elif self.kind=='novotent':
            self.sales['salesFields']['description4']='72'
            assert request(self.gateway,'/api/sales-save',self.sales,self.auth)[0]==200

    def verify(self, data):
        if self.kind=='novotent':
            container='novotent-integration-postgres-test-1'
            for command in (['dropdb','--if-exists'],['createdb']):
                subprocess.run(['docker','exec',container,*command,'-U','novotent_test','verify_backup'],check=True,capture_output=True,timeout=30)
            with (data/'postgres.dump').open('rb') as stream:
                subprocess.run(['docker','exec','-i',container,'pg_restore','-U','novotent_test','-d','verify_backup','--exit-on-error'],stdin=stream,check=True,capture_output=True,timeout=30)
        for backup in data.rglob('*.backup'):
            with contextlib.closing(sqlite3.connect('file:'+backup.as_posix()+'?mode=ro&immutable=1',uri=True)) as db:
                assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'

    def close(self):
        with self.operation_lock:
            for release in self.instances:self.stop(release)
        for server in reversed(self.http_servers):server.shutdown();server.server_close()
        for log in self.logs:log.close()

    def voice_readiness_probe(self):
        source=self.sources/'transcribator-audio-pc_screen/voice/orchestrator'
        runtime=self.root/'voice-probe/application'
        copy_source(source,runtime/'voice/orchestrator')
        data=self.root/'voice-probe/data';data.mkdir(parents=True)
        port=free_port();base='http://127.0.0.1:'+str(port)
        unavailable_model_port=free_port()
        env={k:v for k,v in os.environ.items() if k.upper() in ('PATH','SYSTEMROOT','WINDIR','TEMP','TMP','USERPROFILE')}
        env.update(DEPLOY_ENV='test',PYTHONIOENCODING='utf-8',STATE_DIR=str(data/'state'),
                   SETTINGS_FILE=str(data/'settings.json'),ENV_FILE=str(data/'nonexistent.env'),
                   AUDIO_DIR=str(data/'audio'),OUTPUT_DIR=str(data/'output'),
                   WEBUI_USER='test-admin',WEBUI_PASSWORD='synthetic-test-password',
                   SECRET_KEY='synthetic-secret-for-local-voice-test',API_KEY='synthetic-local-api-key',
                   TRANSCRIBER_URL='http://127.0.0.1:'+str(unavailable_model_port),DIARIZATION='false',
                   LOG_DIR=str(data/'logs'),MIN_FREE_JOB_DISK_GB='0',PYTHONUNBUFFERED='1')
        with (self.root/'runs/voice-probe.log').open('wb') as log:
            process=subprocess.Popen([sys.executable,str(ROOT/'real_runtime.py'),'voice',str(runtime),str(port)],
                cwd=runtime,env=env,stdout=log,stderr=log,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            try:
                for _ in range(120):
                    if process.poll() is not None:raise RuntimeError('Voice API exited; inspect private run log')
                    try:
                        if request(base,'/live')[0]==200:break
                    except OSError:pass
                    time.sleep(.25)
                else:raise RuntimeError('Voice API startup timeout')
                status,body,_=request(base,'/health')
                assert status==503 and body['ready'] is False, 'Unavailable model must block readiness'
                return {'scenario':'voice-model-readiness','status':'blocked_without_model',
                        'liveness_http':200,'readiness_http':503,'background_ingest':'disabled'}
            finally:
                process.terminate()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--sources',type=Path,required=True)
    parser.add_argument('--project',choices=['designer','novotent','transcriber'],required=True)
    args=parser.parse_args()
    app=RealProject(args.project,args.sources.resolve())
    try:
        app.start('old',app.root/'data');app.setup_controller()
        app.health('old');app.seed();app.business_check()
        results=[]
        for failure in (None,'post_check'):
            app.failure=failure
            reads=[];read_errors=[];finished=threading.Event()
            def live_reads():
                while not finished.is_set():
                    try:
                        path='/status-matrix' if app.kind=='novotent' else app.ready_path()
                        status,_,headers=request(app.gateway,path,headers=app.auth if app.kind=='novotent' else None)
                        reads.append(headers.get('X-Deployment-Release'))
                        if status!=200:read_errors.append(status)
                    except Exception:read_errors.append('connection-error')
                    finished.wait(.15)
            monitor=threading.Thread(target=live_reads,daemon=True);monitor.start()
            try:
                result=Pilot(app.root).deploy(app.root/'incoming/new')
                time.sleep(.25)
            finally:
                finished.set();monitor.join(timeout=35)
            expected='success' if failure is None else 'rolled_back'
            assert result['status']==expected,result
            if failure is None:
                assert not read_errors,('reads interrupted during healthy switch',read_errors)
                assert len(set(reads))>=2, 'Client did not observe both real application instances'
            status,_,headers=request(app.gateway,app.ready_path(),app.ready_data())
            assert status==200
            assert headers['X-Deployment-Release']==app.active
            app.business_check()
            if failure is None:
                app.change_after_switch();app.business_check()
            results.append({'scenario':failure or 'healthy','status':result['status'],'http':status,
                            'business_data_preserved':True,'live_read_checks':len(reads),'transient_read_errors':len(read_errors)})
        restored=Pilot(app.root).restore_snapshot(result['run'],'recovery-check')
        for release in app.instances:app.stop(release)
        recovery='restored-'+uuid4().hex
        shutil.copytree(restored/'release',app.root/'releases'/recovery)
        if app.kind=='novotent':app.database_override='verify_backup'
        app.start(recovery,restored/'data');app.active=recovery
        app.health(recovery);app.business_check()
        results.append({'scenario':'restore-backup-and-restart','status':'success','business_data_preserved':True})
        if app.kind=='transcriber':results.append(app.voice_readiness_probe())
        print(json.dumps({'project':args.project,'results':results,'workspace':str(app.root)},indent=2))
    finally:app.close()

if __name__=='__main__':main()
