"""Start, switch and roll back copied VM releases against a fresh restored DB."""
import argparse
from contextlib import closing
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4

from backup_application_state import private_directory,real,digest
from verify_database_backup import command,environment,NativeCommandError


def port():
    while True:
        with socket.socket() as s:s.bind(('127.0.0.1',0));number=s.getsockname()[1]
        if number not in (80,443,987,3000,5432):return number


def call(number,path,data=None,token=None,timeout=20):
    conn=http.client.HTTPConnection('127.0.0.1',number,timeout=timeout)
    headers={'Content-Type':'application/json'}
    if token:headers['Authorization']='Bearer '+token
    try:
        conn.request('POST' if data is not None else 'GET',path,json.dumps(data) if data is not None else None,headers)
        response=conn.getresponse();body=response.read();status=response.status;headers={k.lower():v for k,v in response.getheaders()}
        try:body=json.loads(body)
        except ValueError:pass
        return status,body,headers
    finally:conn.close()


def check_tree(root,files):
    root=real(root)
    for name,expected in files.items():
        path=real(root/name)
        if not path.is_relative_to(root) or digest(path)!=expected:raise ValueError('Snapshot integrity mismatch')


def complete_state_snapshot(config,progress):
    state=real(config['stateBackup'])
    if not state.is_relative_to(real(config['root'])):raise ValueError('State backup must stay under deployment root')
    manifest=json.loads((state/'private-manifest.json').read_text(encoding='utf-8'))
    if manifest.get('sourceBackupSchema')==2:return config,None
    from backup_application_state import backup
    progress('refresh-complete-source-backup')
    result=backup(config['dependencySource'],config['root'],progress)
    return {**config,'stateBackup':result['backupDirectory']},result


def run(config,kit,progress):
    root=real(config['root']);kit=real(kit)
    pgbackup=real(config['databaseBackup']);state=real(config['stateBackup'])
    if not all(p.is_relative_to(root) for p in (pgbackup,state)):raise ValueError('Backups must stay under deployment root')
    pgmeta=json.loads((pgbackup/'verification.json').read_text(encoding='utf-8'))
    if pgmeta['status']!='backup-restored-and-verified' or digest(pgbackup/'postgres.dump')!=pgmeta['dumpSha256']:
        raise ValueError('Database backup integrity failure')
    manifest=json.loads((state/'private-manifest.json').read_text(encoding='utf-8'))
    progress('snapshot-integrity');check_tree(state/'snapshot',manifest['files'])
    staged=real(config['stagedRelease']);release=json.loads((staged/'release-manifest.json').read_text(encoding='utf-8'))
    if release.get('frontend')!='production-build':raise ValueError('Compiled release required')
    check_tree(staged/'application',release['files'])
    previous=json.loads((kit/'previous-frontend.json').read_text(encoding='utf-8'))
    source_matches=True;previous_git_commit=previous['commit'] if previous.get('identityKind','git-commit')=='git-commit' else None
    for name,expected in previous['sourceFiles'].items():
        path=state/'snapshot/application'/name
        if not path.is_file():source_matches=False;continue
        content=path.read_bytes()
        if expected['normalizeLf']:content=content.replace(b'\r\n',b'\n')
        if hashlib.sha256(content).hexdigest()!=expected['sha256']:source_matches=False
    servers=[p for p in (root/'tools').glob('native-postgresql-13-*') if (p/'.native-pg-test-only').is_file()]
    if len(servers)!=1:raise ValueError('Expected one verified native PostgreSQL installation')
    server=real(servers[0]);client=server/'bin'
    for name,expected in config['serverFiles'].items():
        if digest(real(server/name))!=expected:raise ValueError('Native server integrity failure')
    if not str(root).isascii():raise ValueError('ASCII deployment root required')
    if shutil.disk_usage(root).free<1024**3:raise ValueError('Insufficient rehearsal disk space')
    work=root/('vm-rehearsal-'+uuid4().hex);private_directory(work)
    (work/'.vm-rehearsal-only').write_text('copied data and loopback listeners only')
    password=secrets.token_urlsafe(32);login=secrets.token_urlsafe(32);session=secrets.token_urlsafe(48)
    env=environment();env.update(PGCLIENTENCODING='UTF8',LC_ALL='C',LANG='C',PYTHONUTF8='1',PYTHONIOENCODING='utf-8')
    pg_env={**env,'PGPASSWORD':password};pgport=port();data=work/'database';pw=work/'password.tmp';pw.write_text(password,encoding='ascii')
    processes=[];logs=[];started=False;result=None
    try:
        progress('copied-application-sources')
        previous_runtime=work/'previous';candidate_runtime=work/'candidate'
        shutil.copytree(state/'snapshot/application',previous_runtime)
        shutil.copytree(staged/'application',candidate_runtime)
        if source_matches:shutil.copytree(kit/'previous-build',previous_runtime/'build',dirs_exist_ok=True)
        else:
            from rebuild_snapshot_frontend import rebuild
            previous['commit']=rebuild(previous_runtime,config['dependencySource'],work,kit,progress)
            previous_git_commit=None
        progress('fresh-test-postgres')
        command(client/'initdb.exe',['-D',data,'-U','rehearsal','-A','scram-sha-256','--pwfile',pw,'--locale=C','--encoding=UTF8'],env)
        pw.unlink();started=True
        command(client/'pg_ctl.exe',['-D',data,'-l',work/'postgres.log','-o',f'-h 127.0.0.1 -p {pgport} -F','-w','start'],env)
        common=['-h','127.0.0.1','-p',pgport,'-U','rehearsal','--no-password']
        command(client/'psql.exe',['-X',*common,'-d','postgres','-v','ON_ERROR_STOP=1','-c','CREATE DATABASE rehearsal'],pg_env)
        command(client/'pg_restore.exe',[*common,'-d','rehearsal','--no-owner','--no-privileges','--exit-on-error',pgbackup/'postgres.dump'],pg_env)
        progress('copied-application-and-chats')
        chats=list((state/'snapshot/chats').rglob('*.sqlite3'))
        preferred=[p for p in chats if p.name=='dev-chats.sqlite3']
        if len(preferred or chats)!=1:raise ValueError('Expected one active copied chat database')
        chat=work/'copied-chat.sqlite3';shutil.copyfile((preferred or chats)[0],chat)
        for runtime in (previous_runtime,candidate_runtime):
            if any(runtime.glob('.env*')):raise ValueError('Production configuration forbidden in runtime')
            if (state/'snapshot/attachments').exists():shutil.copytree(state/'snapshot/attachments',runtime/'tzv5_files',dirs_exist_ok=True)
        ports={};
        for label,runtime in (('previous',previous_runtime),('candidate',candidate_runtime)):
            progress(label+'-backend-start')
            number=port();ports[label]=number
            cfg={'runtime':str(runtime),'workspace':str(work),'databasePort':pgport,'databasePassword':password,
                 'loginPassword':login,'sessionSecret':session,'chat':str(chat),'port':number,'instance':label}
            cfgpath=work/(label+'-private.json');cfgpath.write_text(json.dumps(cfg),encoding='utf-8')
            log=(work/(label+'.log')).open('wb');logs.append(log)
            process=subprocess.Popen([sys.executable,str(kit/'vm_candidate_child.py'),str(cfgpath)],env=env,stdout=log,stderr=log,
                                     creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0));processes.append(process)
            for _ in range(150):
                if process.poll() is not None:raise RuntimeError(label+' backend exited')
                try:
                    if call(number,'/auth/login',{'username':'admin','password':login})[0]==200:break
                except OSError:pass
                time.sleep(.2)
            else:raise TimeoutError(label+' backend startup')
        pointer=work/'front.json';frontport=port()
        def switch(label):
            runtime=previous_runtime if label=='previous' else candidate_runtime
            commit=previous['commit'] if label=='previous' else release['commit']
            temporary=work/'front.next.json';temporary.write_text(json.dumps({'commit':commit,'build':str(runtime/'build'),'backendPort':ports[label]}),encoding='utf-8')
            os.replace(temporary,pointer)
        switch('previous')
        log=(work/'gateway.log').open('wb');logs.append(log)
        gateway=subprocess.Popen([shutil.which('node'),str(kit/'novotent_gateway.cjs'),str(pointer),str(frontport)],env=env,stdout=log,stderr=log,
                                 creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0));processes.append(gateway)
        for _ in range(50):
            try:
                if call(frontport,'/__release')[0]==200:break
            except OSError:pass
            time.sleep(.2)
        def checks(label):
            status,body,headers=call(frontport,'/__backend/auth/login',{'username':'admin','password':login})
            if status!=200 or headers.get('x-rehearsal-instance')!=label:raise ValueError('Wrong backend after switch')
            token=body['user']['access_token']
            expected=previous['commit'] if label=='previous' else release['commit']
            if call(frontport,'/__release')[1]['commit']!=expected:raise ValueError('Wrong compiled UI after switch')
            if call(frontport,'/sales')[0]!=200:raise ValueError('Compiled UI unavailable')
            for source in ('tzv5_data','pnktodv4_data','mounting_versions','kto_fallback_dates','kp_postavki_versions','calculation_versions','gd_version'):
                if call(frontport,'/__backend/api/department-versions',{'source':source},token)[0]!=200:raise ValueError('Department list check failed')
            if call(frontport,'/__backend/status-matrix',{},token)[0]!=200:raise ValueError('Status matrix check failed')
            if call(frontport,'/__backend/api/hangar-chat/rooms',token=token)[0]!=200:raise ValueError('Copied chat check failed')
            return token
        def excel(token):
            version='CI-rehearsal-'+uuid4().hex
            status,body,_=call(frontport,'/__backend/update-norms-b',{'version_name':version,
                'values':{'0':60,'1':24,'2':4,'21':'1,2','22':'3,7'}},token,timeout=180)
            if status!=200 or not body.get('success') or not body.get('results'):raise ValueError('Copied native Excel calculation failed')
            return version
        progress('previous-ui-and-api');token=checks('previous')
        progress('previous-native-excel');excel(token)
        progress('candidate-ui-and-api');switch('candidate');token=checks('candidate')
        progress('candidate-native-excel');calculated=excel(token)
        progress('candidate-failure-and-rollback');processes[1].terminate();processes[1].wait(timeout=15)
        # Health failure is the rollback trigger; the stable gateway stays alive.
        if call(frontport,'/__backend/auth/login',{'username':'admin','password':login})[0]<500:raise ValueError('Failure injection not detected')
        switch('previous');token=checks('previous')
        status,body,_=call(frontport,'/__backend/get-norms-b/'+calculated,token=token)
        if status!=200 or not body.get('success'):raise ValueError('Candidate calculation unreadable after rollback')
        with closing(sqlite3.connect(chat.as_uri()+'?mode=ro',uri=True)) as db:
            if db.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise ValueError('Chat integrity after rollback')
        result={'status':'vm-candidate-and-rollback-verified','productionEnabled':False,'productionDatabaseAccessed':False,
                'sourceFilesModified':False,'previousCommit':previous_git_commit,'candidateCommit':release['commit'],
                'previousBuildIdentity':previous['commit'],'previousFrontendRebuiltFromSnapshot':not source_matches,
                'previousFrontendBuiltFromMatchingSource':source_matches,'originalServedDevBundleCaptured':False,
                'departmentListsChecked':7,'copiedChatChecked':True,'mailEnabled':False,'listeners':'loopback-only',
                'excelCalculationChecked':True,'nativeExcelCalculationsChecked':2,'candidateCalculationReadableAfterRollback':True,
                'productionCutoverEnabled':False,'workspace':str(work)}
        check_tree(state/'snapshot',manifest['files'])
        if digest(pgbackup/'postgres.dump')!=pgmeta['dumpSha256']:raise ValueError('Source backup changed')
    finally:
        pw.unlink(missing_ok=True)
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
                try:process.wait(timeout=15)
                except subprocess.TimeoutExpired:process.kill();process.wait(timeout=10)
        for log in logs:log.close()
        from owned_excel import cleanup
        try:cleanup(work)
        finally:
            if started:command(client/'pg_ctl.exe',['-D',data,'-m','fast','-w','stop'],env,timeout=60)
    result.update(testProcessesStopped=True,testPostgresStopped=True)
    return result


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',type=Path,required=True);args=parser.parse_args()
    report={'status':'vm-rehearsal-failed','productionEnabled':False,'productionDatabaseAccessed':False,'phase':'kit-integrity'}
    try:
        kit=args.config.parent.resolve();manifest=json.loads((kit/'rehearsal-kit-manifest.json').read_text(encoding='utf-8'))
        check_tree(kit,manifest['files'])
        cfg=json.loads(args.config.read_text(encoding='utf-8'))
        if os.name=='nt' and (kit/'inspect_production_processes.ps1').is_file():
            try:
                result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',str(kit/'inspect_production_processes.ps1'),
                                       '-ProjectPath',cfg['dependencySource']],capture_output=True,timeout=30)
                report['productionProcessInspection']=json.loads(result.stdout.decode('utf-8-sig'))
            except Exception as error:report['productionProcessInspection']={'status':'unavailable','errorType':type(error).__name__}
        def progress(phase):report.update(phase=phase);print('Checking: '+phase,flush=True)
        cfg,refreshed=complete_state_snapshot(cfg,progress)
        if refreshed:report['refreshedStateBackup']=refreshed
        report.update(run(cfg,kit,progress),phase='completed')
    except NativeCommandError as error:report.update(errorType=type(error).__name__,tool=error.tool,exitCode=error.code,reason=error.reason)
    except Exception as error:
        report['errorType']=type(error).__name__
        if type(error) is ValueError:report['reason']=str(error)
    (args.config.parent/'vm-rehearsal-report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(report['status']+'. Send vm-rehearsal-report.json only; keep workspace and logs private.')
    if report['status']!='vm-candidate-and-rollback-verified':raise SystemExit(1)


if __name__=='__main__':main()
