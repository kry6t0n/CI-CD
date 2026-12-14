"""Install a commissioned supervisor without replacing or stopping the running app."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from datetime import datetime,timezone

from backup_application_state import private_directory,real
from vm_candidate_rehearsal import check_tree
from operations_integrity import inventory,control_inventory,compare
from operations_mail import settings,Outbox
from production_frontend_patch import apply as apply_frontend
from production_bootstrap import static_launcher


def install(kit):
    report={'status':'operations-install-blocked','productionProcessesStopped':False,'productionDataModified':False}
    try:
        manifest=json.loads((kit/'operations-kit-manifest.json').read_text(encoding='utf-8'))
        check_tree(kit,manifest['files'])
        cfg=json.loads((kit/'operations-install-config.json').read_text(encoding='utf-8'))
        root=real(cfg['root']);active=json.loads((root/'active-production.json').read_text(encoding='utf-8'))
        approved=json.loads((kit/'verified-production-report.json').read_text(encoding='utf-8'))
        if active['activeCommit']!=approved['activeCommit'] or active['activeRuntime']!=approved['activeRuntime']:
            raise ValueError('Active deployment differs from verified production report')
        if not (Path(active['workspace'])/'.production-bootstrap-only').is_file():raise ValueError('Expected managed deployment')
        staged=Path(cfg['stagedRelease']);release=json.loads((staged/'release-manifest.json').read_text())
        if release['commit']!=active['activeCommit']:raise ValueError('Staged release mismatch')
        check_tree(Path(active['activeRuntime']),release['files'])
        runtime=Path(active['activeRuntime'])
        expected_launcher=static_launcher((staged/'application/scripts/start-vm-prod-data.js').read_text(encoding='utf-8'))
        if (runtime/'scripts/start-production-static.js').read_text(encoding='utf-8')!=expected_launcher:
            raise ValueError('Production launcher differs from the tested launcher')
        for name,relative in (('novotent_gateway.cjs','deploy-cicd/novotent_gateway.cjs'),('production_backend_entry.py','deploy-cicd/backend_entry.py')):
            if hashlib.sha256((runtime/relative).read_bytes()).hexdigest()!=hashlib.sha256((kit/name).read_bytes()).hexdigest():
                raise ValueError('Production control file differs from tested version')
        ops=root/'operations'
        control_files={name:h for name,h in manifest['files'].items() if name.endswith(('.py','.ps1','.cjs'))}
        if ops.exists():
            if not (ops/'.operations-installation').is_file():raise ValueError('Operations directory belongs to another installation')
            check_tree(ops,control_files)
        else:
            private_directory(ops)
            for name in control_files:shutil.copyfile(kit/name,ops/name)
            (ops/'.operations-installation').write_text('managed operations')
        source=real(cfg['source']);values=settings(source)
        secrets=[v for k,v in values.items() if any(s in k for s in ('PASSWORD','SECRET','TOKEN','KEY'))]
        if (ops/'integrity-baseline.json').exists():
            established=json.loads((ops/'integrity-baseline.json').read_text(encoding='utf-8'))
            for item in established.values():
                current=(control_inventory if item.get('control') else inventory)(item['root'],secrets)
                if compare(item['files'],current):raise ValueError('Files changed since first setup; existing baseline was preserved')
        baselines={}
        for label,runtime in (('active',Path(active['activeRuntime'])),('previous',Path(active['workspace'])/'previous'),('original',source)):
            baselines[label]={'root':str(runtime),'commit':active['activeCommit'] if label=='active' else '', 'files':inventory(runtime,secrets)}
        baselines['supervisor']={'root':str(ops),'control':True,'files':control_inventory(ops,secrets)}
        if not (ops/'integrity-baseline.json').exists():
            (ops/'integrity-baseline.json').write_text(json.dumps(baselines,ensure_ascii=False),encoding='utf-8')
        cfg.update(python=str(source/'.venv/Scripts/python.exe'),node=shutil.which('node'),taskName='NovotentProductionSupervisor')
        prior_config=json.loads((ops/'config.json').read_text(encoding='utf-8-sig')) if (ops/'config.json').exists() else {}
        cfg['installedAt']=prior_config.get('installedAt',datetime.now(timezone.utc).isoformat())
        cfg['allowApplicationStart']=bool(prior_config.get('allowApplicationStart',False))
        if not cfg['node']:raise ValueError('Node not installed')
        discovery=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-File',str(ops/'discover_update_reports.ps1'),'-Root',str(root)],check=True,capture_output=True,text=True,encoding='utf-8',timeout=30)
        cfg['reports']=sorted(set(prior_config.get('reports',[]))|set(json.loads(discovery.stdout)))
        (ops/'config.json').write_text(json.dumps(cfg,indent=2),encoding='utf-8')
        if (kit/'frontend-patch.json').exists():
            ui=apply_frontend(root,kit,active);report['frontend']=ui
            # A verified frontend-only change is an approved deployment, not manual drift.
            baselines['active']['files']=inventory(active['activeRuntime'],secrets)
            baselines['frontend']={'root':str(Path(ui['build']).parent),'commit':ui['commit'],'files':inventory(Path(ui['build']).parent,secrets)}
            (ops/'integrity-baseline.json').write_text(json.dumps(baselines,ensure_ascii=False),encoding='utf-8')
        outbox=Outbox(ops)
        test_event=outbox.enqueue('mail-test','installation-'+active['activeCommit'],
            'Подключение уведомлений авторасчётки.\nАдресат настроен.\nУстановленная версия: '+active['activeCommit']+
            '\nПроверяются сбои обновления, откаты и ручные изменения кода, настроек и Excel-шаблонов.\nЭто одно проверочное письмо; рабочие данные не менялись.')
        mail=outbox.flush(source,cfg['recipient'])
        report['mail']=mail
        with outbox.db() as db:test_sent=db.execute('SELECT sent FROM events WHERE id=?',(test_event,)).fetchone()[0] is not None
        # SMTP failure must not prevent installing the boot task; durable outbox retries.
        subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(ops/'register_production_task.ps1'),'-OperationsDir',str(ops)],check=True)
        task=json.loads((ops/'task-install-report.json').read_text(encoding='utf-8-sig'))
        report['task']=task
        if task['status'] not in ('startup-task-installed','monitor-task-installed'):raise ValueError('Scheduled task not installed; current application left running')
        deadline=time.monotonic()+60
        while time.monotonic()<deadline and not (ops/'operations-status.json').exists():time.sleep(1)
        if not (ops/'operations-status.json').exists():raise ValueError('Task registered but monitor heartbeat not observed')
        status=json.loads((ops/'operations-status.json').read_text())
        enabled=task['status']=='startup-task-installed'
        report.update(status='operations-installed' if enabled else 'operations-installed-monitoring-only',monitor=status,autostartConfigured=enabled,rebootTested=False,
                      smtpAccepted=test_sent,mailDeliveryToInboxVerified=False)
    except Exception as error:
        report['errorType']=type(error).__name__
        if type(error) is ValueError:report['reason']=str(error)
    (kit/'operations-install-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(report['status']+'. Send operations-install-report.json. Existing application was not stopped.',flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--kit',type=Path,required=True);a=p.parse_args();install(a.kit.resolve())
