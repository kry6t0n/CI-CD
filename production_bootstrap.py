"""First Windows rollout after a verified VM rehearsal. No automatic data restore."""
import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time
from uuid import uuid4

from backup_application_state import backup,private_directory,real,digest
from verify_database_backup import verify_backup,environment
from vm_candidate_rehearsal import check_tree,call
from operations_mail import alert_from_report


def static_launcher(text):
    old="spawn(process.execPath, [path.join(root, 'node_modules', 'react-scripts', 'bin', 'react-scripts.js'), 'start'], { cwd: root, env, stdio: 'inherit' })"
    new="spawn(process.execPath, [path.join(root, 'deploy-cicd', 'novotent_gateway.cjs'), path.join(root, 'deploy-cicd', 'frontend.json'), '3000', '0.0.0.0'], { cwd: root, env, stdio: 'inherit' })"
    if text.count(old)!=1:raise ValueError('Unexpected production launcher; no working files were changed')
    transformed=text.replace(old,new)
    backend="spawn(python, ['app.py']"
    if transformed.count(backend)!=1:raise ValueError('Unexpected backend launch command')
    transformed=transformed.replace(backend,"spawn(python, [path.join(root, 'deploy-cicd', 'backend_entry.py')]")
    anchor='const python ='
    if transformed.count(anchor)!=1:raise ValueError('Unexpected launcher authentication anchor')
    return transformed.replace(anchor,"fs.writeFileSync(path.join(root, 'deploy-cicd', 'health-auth.json'), JSON.stringify({password: env.AUTH_PASSWORD_ADMIN}), {mode: 0o600});\n"+anchor)


def assert_ports_free():
    for number in (3000,987):
        with socket.socket() as probe:
            probe.settimeout(1)
            if probe.connect_ex(('127.0.0.1',number))==0:raise OSError('Working port is still accepting connections')


def terminate_owned(process):
    if process.poll() is None:
        subprocess.run(['taskkill.exe','/PID',str(process.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
        process.wait(timeout=15)


def rollout(cfg,kit,report,progress):
    from dotenv import dotenv_values
    if os.name!='nt':raise ValueError('Windows VM only')
    root=real(cfg['root']);source=real(cfg['dependencySource']);staged=real(cfg['stagedRelease'])
    gate=json.loads((kit/'verified-vm-report.json').read_text(encoding='utf-8'))
    if gate.get('status')!='vm-candidate-and-rollback-verified' or not gate.get('excelCalculationChecked'):
        raise ValueError('Successful native VM rehearsal required')
    release=json.loads((staged/'release-manifest.json').read_text(encoding='utf-8'))
    if release['commit']!=gate['candidateCommit']:raise ValueError('Candidate changed after rehearsal')
    report.update(candidateCommit=release['commit'],previousCommit=gate['previousBuildIdentity'])
    check_tree(staged/'application',release['files'])
    baseline=real(gate['refreshedStateBackup']['backupDirectory'])
    tested=json.loads((baseline/'private-manifest.json').read_text(encoding='utf-8'))
    for name,h in tested['files'].items():
        if name.startswith('application/') and digest(real(source/name[len('application/'):]))!=h:
            raise ValueError('Working code changed since rehearsal; rollout blocked')
    local=dotenv_values(source/'.env',encoding='utf-8-sig')
    global_config=dotenv_values(source/'.env_global',encoding='utf-8-sig')
    if any(global_config.get(p+'_NAME')!='novotent_xslx' for p in ('DB_PRIMARY','DB_BACKUP')):raise ValueError('Expected production database configuration')
    admin=local.get('AUTH_PASSWORD_ADMIN') or os.environ.get('AUTH_PASSWORD_ADMIN')
    if not admin:raise ValueError('Administrator login is not configured; rollout blocked')
    progress('working-ports-must-be-free')
    try:assert_ports_free()
    except OSError:raise ValueError('Stop the previous application with Ctrl+C in its window, then run UPDATE-PROD.cmd again; no processes were stopped')
    servers=[p for p in (root/'tools').glob('native-postgresql-13-*') if (p/'.native-pg-test-only').is_file()]
    if len(servers)!=1:raise ValueError('Expected verified PostgreSQL tools')
    server=real(servers[0])
    check_tree(server,cfg['serverFiles'])
    progress('fresh-readonly-database-backup-and-restore')
    pg=verify_backup(source,root,server,server/'bin',progress=progress)
    progress('fresh-application-state-backup')
    state=backup(source,root,progress)
    work=root/('production-'+uuid4().hex);private_directory(work)
    (work/'.production-bootstrap-only').write_text('managed first rollout')
    report.update(workspace=str(work),freshDatabaseBackup=pg['backupDirectory'],freshStateBackup=state['backupDirectory'])
    old=work/'previous';new=work/'candidate'
    shutil.copytree(Path(state['backupDirectory'])/'snapshot/application',old)
    shutil.copytree(staged/'application',new)
    previous_work=real(gate['workspace'])
    previous_build=previous_work/'previous/build'
    info=json.loads((previous_build/'release.json').read_text(encoding='utf-8'))
    if info['commit']!=gate['previousBuildIdentity']:raise ValueError('Previous tested build identity mismatch')
    shutil.copytree(previous_build,old/'build',dirs_exist_ok=True)
    launcher=static_launcher((staged/'application/scripts/start-vm-prod-data.js').read_text(encoding='utf-8'))
    for runtime,commit in ((old,info['commit']),(new,release['commit'])):
        for name in ('.env','.env_global'):shutil.copyfile(source/name,runtime/name)
        for name in ('.venv','node_modules','.calc-audit','tzv5_files'):
            subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',str(kit/'link_production_directory.ps1'),
                            '-LinkPath',str(runtime/name),'-TargetPath',str(source/name),'-Workspace',str(work)],check=True,capture_output=True,timeout=30)
        (runtime/'scripts/start-production-static.js').write_text(launcher,encoding='utf-8')
        control=runtime/'deploy-cicd';control.mkdir()
        shutil.copyfile(kit/'novotent_gateway.cjs',control/'novotent_gateway.cjs')
        shutil.copyfile(kit/'production_backend_entry.py',control/'backend_entry.py')
        (control/'frontend.json').write_text(json.dumps({'commit':commit,'build':str(runtime/'build'),'backendPort':987}))
    def launch(runtime):
        log=(work/(runtime.name+'-production.log')).open('ab')
        process=subprocess.Popen([shutil.which('node'),str(runtime/'scripts/start-production-static.js')],cwd=runtime,
                                 stdout=log,stderr=log,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        log.close();return process
    def healthy(process,commit,runtime):
        deadline=time.monotonic()+90
        while time.monotonic()<deadline:
            if process.poll() is not None:return False
            try:
                auth_file=runtime/'deploy-cicd/health-auth.json'
                password=json.loads(auth_file.read_text(encoding='utf-8'))['password']
                status,data,_=call(3000,'/__release')
                auth,body,_=call(3000,'/__backend/auth/login',{'username':'admin','password':password})
                if status==200 and isinstance(data,dict) and data.get('commit')==commit and auth==200 and isinstance(body,dict) and body.get('success'):
                    token=body['user']['access_token']
                    for source_table in ('tzv5_data','pnktodv4_data','mounting_versions','kto_fallback_dates','kp_postavki_versions','calculation_versions','gd_version'):
                        if call(3000,'/__backend/api/department-versions',{'source':source_table},token)[0]!=200:return False
                    return call(3000,'/__backend/api/hangar-chat/rooms',token=token)[0]==200
            except (OSError,KeyError,ValueError):pass
            time.sleep(.5)
        return False
    progress('start-production-candidate');process=launch(new)
    if healthy(process,release['commit'],new):
        active=new;active_commit=release['commit'];status='production-updated'
    else:
        terminate_owned(process)
        progress('rollback-to-verified-previous-build');process=launch(old)
        if not healthy(process,info['commit'],old):
            terminate_owned(process);raise ValueError('Both starts failed; original project and fresh backups remain intact; inspect private production logs')
        active=old;active_commit=info['commit'];status='production-rolled-back'
    report.update(status=status,activeRuntime=str(active),activeCommit=active_commit,productionEnabled=True,
                  originalProjectOverwritten=False,productionDataRestored=False,mailMode='unchanged-dry-run',processId=process.pid)
    (active/'deploy-cicd/ready').write_text('health checks passed',encoding='ascii')
    (root/'active-production.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    return process


def main():
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);args=p.parse_args()
    kit=args.config.parent.resolve();report={'status':'production-update-blocked','productionEnabled':False,'phase':'kit-integrity','attemptId':uuid4().hex}
    process=None
    cfg={};maintenance=None
    target=kit/'production-update-report.json'
    def progress(phase):report.update(phase=phase);print('Checking: '+phase,flush=True)
    try:
        manifest=json.loads((kit/'production-kit-manifest.json').read_text(encoding='utf-8'));check_tree(kit,manifest['files'])
        cfg=json.loads(args.config.read_text(encoding='utf-8'))
        ops=Path(cfg['root'])/'operations'
        if (ops/'config.json').exists():
            maintenance=ops/'maintenance.json'
            maintenance.write_text(json.dumps({'expires':time.time()+3600}),encoding='utf-8')
        process=rollout(cfg,kit,report,progress)
        if maintenance:
            from operations_integrity import approve_deployment
            approve_deployment(cfg['root'],report)
        if report['status']=='production-rolled-back':alert_from_report(cfg['root'],report,str(target)+'|'+report['attemptId'])
        if maintenance:maintenance.unlink(missing_ok=True)
        report['phase']='running';target.write_text(json.dumps(report,indent=2),encoding='utf-8')
        print(report['status']+'. Site uses the existing port 3000. Refresh browser once. Keep this window open. Send production-update-report.json.',flush=True)
        exit_code=process.wait()
        report.update(status='production-process-exited',phase='stopped',exitCode=exit_code)
        target.write_text(json.dumps(report,indent=2),encoding='utf-8')
    except KeyboardInterrupt:
        if process:terminate_owned(process)
    except Exception as error:
        report.update(errorType=type(error).__name__)
        if type(error) is ValueError:report['reason']=str(error)
        target.write_text(json.dumps(report,indent=2),encoding='utf-8');print('Stopped: '+report.get('reason',report['errorType'])+'. Send production-update-report.json.',flush=True)
        try:
            if cfg:alert_from_report(cfg['root'],report,str(target)+'|'+report['attemptId'])
        except Exception:pass
    finally:
        if maintenance:maintenance.unlink(missing_ok=True)


if __name__=='__main__':main()
