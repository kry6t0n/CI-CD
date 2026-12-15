"""Interactive Windows release worker with preflight and file rollback."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from uuid import uuid4

from backup_application_state import backup,private_directory,digest
from verify_database_backup import verify_backup
from stage_novotent_release import stage
from production_frontend_patch import apply,replace_json
from production_watchdog import save,health
from production_bootstrap import terminate_owned
from operations_integrity import inventory,compare,control_inventory
from operations_mail import settings,Outbox,redact


def update(root,kit,request=None):
    root=Path(root).resolve();kit=Path(kit).resolve();ops=root/'operations'
    cfg=json.loads((ops/'config.json').read_text(encoding='utf-8-sig'))
    delivery=json.loads((ops/'delivery-config.json').read_text(encoding='utf-8-sig'))
    active=json.loads((root/'active-production.json').read_text(encoding='utf-8-sig'))
    runtime=Path(active['activeRuntime']);before=json.loads((runtime/'deploy-cicd/frontend.json').read_text(encoding='utf-8-sig'))
    identity=uuid4().hex;report={'status':'update-blocked','attemptId':identity,'previousCommit':active['activeCommit'],'productionDataRestored':False}
    if request is not None:
        report.update(requestRunId=request['runId'],requestMode=request['mode'])
    checkpoint=ops/'constructor-checkpoint.json'
    def checkpoint_phase(phase):
        if request is not None:
            save(checkpoint,{'runId':request['runId'],'commit':request['commit'],'mode':request['mode'],
                            'phase':phase,'attemptId':identity,'runtime':str(runtime),'fileBackup':str(work) if work else None})
    target=ops/'constructor-update-report.json';process=None;stopped=False;monitor_stopped=False;work=None;paused=False;maintenance=False
    def control(action):
        return subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(kit/'backend_process_control.ps1'),'-Runtime',str(runtime),'-OperationsDir',str(ops),'-Action',action],check=True,capture_output=True,timeout=90)
    def launch():
        log=(work/'application.log').open('ab')
        child=subprocess.Popen([cfg['node'],str(runtime/'scripts/start-production-static.js')],cwd=runtime,stdout=log,stderr=log,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0));log.close()
        return child
    def wait_healthy(child,commit):
        deadline=time.monotonic()+90
        while child.poll() is None and time.monotonic()<deadline:
            if health(commit,startup=True,runtime=runtime):return True
            time.sleep(1)
        return False
    try:
        checkpoint_phase('verification')
        print('Verifying successful GitHub release; current application stays running.',flush=True)
        staged_result=stage(root,{'repository':delivery['repository'],'branch':delivery['branch']})
        if staged_result['status'] not in ('already-staged','artifact-staged'):raise ValueError('Successful release required')
        staged=root/'incoming'/f"run-{staged_result['runId']}-artifact-{staged_result['artifactId']}-{staged_result['commit'][:12]}"
        manifest=json.loads((staged/'release-manifest.json').read_text(encoding='utf-8-sig'))
        expected='3ae29a0f5b91d56ede893bf8be628ac926a4d5c0'
        if request is not None:
            expected=request['commit']
            if (request['mode'] not in ('constructor-check','constructor-update','application-check','application-update')
                    or request['runId']!=staged_result['runId'] or staged_result['commit']!=expected):
                raise ValueError('Request superseded or invalid')
        if manifest['commit']!=expected:raise ValueError('Unexpected candidate; reviewed constructor release required')
        report['candidateCommit']=expected
        values=settings(cfg['source']);secrets=[v for k,v in values.items() if any(s in k for s in ('PASSWORD','TOKEN','SECRET','KEY'))]
        baseline=json.loads((ops/'integrity-baseline.json').read_text(encoding='utf-8-sig'))
        for entry in baseline.values():
            if not entry.get('control'):
                entry['files']={n:v for n,v in entry['files'].items() if not n.startswith('backend/modules/backups/')}
            reader=control_inventory if entry.get('control') else inventory
            if compare(entry['files'],reader(entry['root'],secrets)):raise ValueError('Manual changes require review')
        if request is None:
            # Upgrade only the reviewed monitor helper after its old hash was checked.
            integrity_target=ops/'operations_integrity.py'
            shutil.copyfile(integrity_target,ops/('integrity-before-'+identity+'.bak'))
            shutil.copyfile(kit/'operations_integrity.py',integrity_target)
            data=integrity_target.read_bytes()
            baseline['supervisor']['files']['operations_integrity.py']={'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data),'text':redact(data.decode('utf-8'),secrets)}
            save(ops/'integrity-baseline.json',baseline)
        removed = [n for n in baseline['active']['files']
                   if n.startswith(('backend/','scripts/','public/'))
                   and n != 'scripts/start-production-static.js' and n not in manifest['files']]
        if removed:raise ValueError('Release removes managed files')
        import application_rollout as rollout
        app=staged/'application'
        broad=request and request['mode'].startswith('application-')
        checking=request and request['mode'].endswith('-check')
        changed=rollout.plan(runtime,app,manifest['files'])
        if not broad and changed!=['backend/modules/department_inputs.py'] and not (checking and not changed):
            raise ValueError('Unexpected non-frontend changes; rollout blocked')
        if not changed and not checking:raise ValueError('Use frontend mode for UI-only releases')
        report['changedModules']=list(changed)
        receipt=ops/'application-verified.json'
        proof={'commit':expected,'baseline':digest(ops/'integrity-baseline.json'),
               'files':{n:h for n,h in manifest['files'].items() if not n.startswith('build/')}}
        if broad and checking:
            receipt.unlink(missing_ok=True)
        if broad and not checking:
            if not receipt.exists() or json.loads(receipt.read_text(encoding='utf-8')).get('release')!=proof:
                raise ValueError('Run application-check on this commit first')
        control('inspect')
        work=root/('constructor-update-'+identity);private_directory(work)
        columns=rollout.additions(app/rollout.SCHEMA) if rollout.SCHEMA in changed else []
        python=rollout.prepare_dependencies(cfg,app,runtime,work,changed)
        packages=[]
        if rollout.REQ in changed:
            packages=sorted(subprocess.check_output([python,'-m','pip','freeze'],text=True,timeout=60).splitlines())
        verified={'release':proof,'packages':packages}
        if broad and not checking and json.loads(receipt.read_text(encoding='utf-8'))!=verified:
            raise ValueError('Dependency versions changed since verification')
        hashes=rollout.snapshot(runtime,work,changed)
        save(work/'templates.json',[n for n in changed if n.endswith('.xlsx')])
        report['fileBackup']=str(work)
        save(work/'before.json',{'active':active,'pointer':before,'baseline':baseline})
        checkpoint_phase('prepared')
        print('Checking both workbook copies through native Excel; working data is not used.',flush=True)
        result=subprocess.run([python,'-X','utf8',str(kit/'native_constructor_gate.py'),'--application',str(staged/'application'),'--workspace',str(work)],capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=180)
        if result.returncode:
            (work/'excel-error.txt').write_text(redact(result.stderr,secrets),encoding='utf-8')
            raise ValueError('Native Excel check failed; application was left running')
        report['nativeExcel']=json.loads(result.stdout)
        if report['nativeExcel'].get('workbookTypes')!=['B','D']:raise ValueError('Incomplete Excel checks')
        if checking and not columns:
            if broad:save(receipt,verified)
            report.update(status='application-verified' if broad else 'constructor-verified',productionChanged=False)
            return report
        print('Making fresh verified database and application-state backups.',flush=True)
        servers=list((root/'tools').glob('native-postgresql-13-*'))
        if len(servers)!=1:raise ValueError('Expected one verified PostgreSQL server cache')
        report['databaseBackup']=verify_backup(Path(cfg['source']),root,servers[0],servers[0]/'bin',columns=columns)['backupDirectory']
        if checking:
            save(receipt,verified)
            report.update(status='application-verified',productionChanged=False)
            return report
        report['stateBackup']=backup(Path(cfg['source']),root)['backupDirectory']
        if request is not None:
            latest=stage(root,{'repository':delivery['repository'],'branch':delivery['branch']})
            if latest.get('status')!='already-staged' or latest.get('runId')!=request['runId'] or latest.get('commit')!=expected:
                raise ValueError('Release superseded during backup')
            for entry in baseline.values():
                reader=control_inventory if entry.get('control') else inventory
                if compare(entry['files'],reader(entry['root'],secrets)):raise ValueError('Files changed during backup')
            if digest(ops/'integrity-baseline.json')!=proof['baseline']:raise ValueError('Baseline changed')
            for n,h in hashes.items():
                if h and digest(work/'before'/n)!=h:raise ValueError('Invalid file backup')
        checkpoint_phase('cutover')
        save(ops/'maintenance.json',{'expires':time.time()+600,'attemptId':identity})
        maintenance=True
        if request is None:control('monitor-stop');monitor_stopped=True
        save(runtime/'deploy-cicd/frontend.json',{**before,'paused':True});paused=True
        print('Waiting for idle backend, then switching verified files and frontend.',flush=True)
        control('stop');stopped=True
        (runtime/'deploy-cicd/ready').unlink(missing_ok=True)
        for n in changed:
            if n==rollout.LAUNCHER:
                rollout.replace(runtime/n,work/'launcher.js',digest(work/'launcher.js'))
            else:rollout.replace(runtime/n,app/n,manifest['files'][n])
        if columns:
            from dotenv import dotenv_values
            db=dotenv_values(Path(cfg['source'])/'.env_global',encoding='utf-8-sig')
            credentials={k:db['DB_PRIMARY_'+v] for k,v in [('host','HOST'),('dbname','NAME'),('user','USER'),('password','PASSWORD')]}
            credentials['port']=int(db.get('DB_PRIMARY_PORT') or 5432)
            if credentials['dbname']!='novotent_xslx':raise ValueError('Unexpected database')
            rollout.migrate(credentials,columns)
            report['additiveColumnsRetainedOnRollback']=columns
        # Keep the old frontend until backend startup is verified.
        replace_json(runtime/'deploy-cicd/frontend.json',before)
        process=launch()
        if not wait_healthy(process,before['commit']):raise ValueError('Candidate backend did not become healthy')
        patch=work/'patch';patch.mkdir();shutil.copytree(staged/'application/build',patch/'frontend-build')
        save(patch/'frontend-patch.json',{'commit':expected,'unchangedFiles':{n:h for n,h in manifest['files'].items() if not n.startswith('build/')},'buildFiles':{n[6:]:h for n,h in manifest['files'].items() if n.startswith('build/')}})
        ui=apply(root,patch,dict(active))
        new_active={**active,'activeCommit':expected,'frontendCommit':expected,'frontendBuild':ui['build'],'processId':process.pid,'constructorUpdateBackup':str(work)}
        replace_json(root/'active-production.json',new_active)
        baseline['active']['files']=inventory(runtime,secrets);baseline['active']['commit']=expected
        baseline['frontend']={'root':str(Path(ui['build']).parent),'commit':expected,'files':inventory(Path(ui['build']).parent,secrets)}
        save(ops/'integrity-baseline.json',baseline)
        (runtime/'deploy-cicd/ready').write_text('native constructor and signed API checks passed')
        if not health(expected,runtime=runtime):raise ValueError('Final signed API check failed')
        report.update(status='application-production-updated' if broad else 'constructor-production-updated',activeCommit=expected,processId=process.pid)
    except Exception as error:
        report['errorType']=type(error).__name__
        if type(error) is ValueError:report['reason']=str(error)
        if stopped:
            if process:terminate_owned(process)
            rollout.restore(runtime,work,hashes)
            replace_json(runtime/'deploy-cicd/frontend.json',before);replace_json(root/'active-production.json',active)
            replace_json(ops/'integrity-baseline.json',json.loads((work/'before.json').read_text(encoding='utf-8'))['baseline'])
            process=launch()
            if wait_healthy(process,before['commit']):
                (runtime/'deploy-cicd/ready').write_text('previous backend restored');report['status']='application-production-rolled-back' if broad else 'constructor-production-rolled-back'
                report['processId']=process.pid
                replace_json(root/'active-production.json',{**active,'processId':process.pid})
                Outbox(ops).enqueue('rollback',identity,'Обновление КТО не прошло. Прежний backend и интерфейс восстановлены. БД не откатывалась.')
            else:report['status']='rollback-start-failed'
        elif paused:
            replace_json(runtime/'deploy-cicd/frontend.json',before)
            paused=False
        Outbox(ops).enqueue('update-failed',identity,json.dumps(report,ensure_ascii=False))
    finally:
        if maintenance:(ops/'maintenance.json').unlink(missing_ok=True)
        if monitor_stopped:control('monitor-start')
        if request is None:report['mail']=Outbox(ops).flush(cfg['source'],cfg['recipient'])
        report['finished']=True
        report['safeTerminal']=(not stopped and not paused) or report['status'] in (
            'application-production-updated','constructor-production-updated',
            'application-production-rolled-back','constructor-production-rolled-back')
        save(target,report)
        checkpoint_phase('complete' if report['safeTerminal'] else 'cutover')
        if request is None:
            tools=json.loads((root/'tools.json').read_text(encoding='utf-8-sig'))
            try:
                from github_delivery import status
                status(tools['gh'],delivery['repository'],report.get('candidateCommit',active['activeCommit']),'constructor-'+identity,
                    'success' if report['status']=='constructor-production-updated' else 'failure',report['status'])
            except Exception:pass
            print(report['status']+'. Result is in GitHub status vm-delivery/constructor. Keep this window open.',flush=True)
    if request is not None:return report
    if process and process.poll() is None:
        try:process.wait()
        except KeyboardInterrupt:terminate_owned(process)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);a=p.parse_args();update(a.root,Path(__file__).resolve().parent)
