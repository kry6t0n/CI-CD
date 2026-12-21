"""Commission GitHub delivery inside an already working VM monitor."""
import argparse
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
from uuid import uuid4
from operations_mail import redact
from production_watchdog import save
from stage_novotent_release import run_gh


def install(root,repo,automatic=False,source_build=False):
    if source_build and not automatic:raise ValueError("Source builds require automatic master mode")
    if not re.fullmatch(r'[\w.-]+/[\w.-]+',repo):raise ValueError('Invalid repository')
    root=Path(root);ops=root/'operations';source=Path(__file__).resolve().parent
    cfg=json.loads((ops/'config.json').read_text(encoding='utf-8-sig'))
    tools=json.loads((root/'tools.json').read_text(encoding='utf-8-sig'));gh=tools['gh']
    user=json.loads(run_gh(gh,['api','user']))['login']
    metadata=json.loads(run_gh(gh,['api','repos/'+repo]))
    if not metadata.get('private'):raise ValueError('Delivery must use the private application repository')
    baselinepath=ops/'integrity-baseline.json';baseline=json.loads(baselinepath.read_text(encoding='utf-8'))
    names=('github_delivery.py','production_watchdog.py','production_frontend_patch.py','stage_novotent_release.py','novotent_release.py',
           'constructor_worker.py','constructor_recovery.py','operations_retention.py','update_constructor_backend.py',
           'source_release.py','application_rollout.py','native_constructor_gate.py','verify_database_backup.py',
           'backend_process_control.ps1','register_constructor_task.ps1')
    backup=ops/('agent-before-'+uuid4().hex);backup.mkdir()
    for name in names:
        destination=ops/name
        if destination.exists():
            expected=baseline['supervisor']['files'].get(name)
            if not expected or hashlib.sha256(destination.read_bytes()).hexdigest()!=expected['sha256']:raise ValueError('Modified controller file; installation blocked')
            shutil.copyfile(destination,backup/name)
    for name in names:
        shutil.copyfile(source/name,ops/name);data=(ops/name).read_bytes()
        baseline['supervisor']['files'][name]={'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data),'text':redact(data.decode('utf-8'))}
    save(baselinepath,baseline)
    save(ops/'delivery-config.json',{'repository':repo,'branch':'master' if automatic else 'modification_1','source':cfg['source'],
        'automaticApplicationUpdates':automatic,'buildProvider':'windows-source' if source_build else 'github-actions',
        'allowedActors':sorted({user,repo.split('/')[0]}),'acceptAfter':datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')})
    subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(source/'repair_operations_task.ps1'),'-OperationsDir',str(ops)],check=True,capture_output=True,timeout=30)
    if automatic:
        subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(ops/'register_constructor_task.ps1'),'-OperationsDir',str(ops)],check=True,capture_output=True,timeout=40)
    active=json.loads((root/'active-production.json').read_text())
    run_gh(gh,['api','repos/'+repo+'/statuses/'+active.get('frontendCommit',active['activeCommit']),'--method','POST','-f','state=success',
        '-f','context=vm-delivery/agent','-f','description=Automatic master delivery enabled' if automatic else 'description=Delivery agent installed; explicit GitHub requests only'])
    if automatic and not source_build:
        run_gh(gh,['workflow','run','release.yml','--repo',repo,'--ref','master','-f','delivery=check'])
    print('DELIVERY_AGENT_INSTALLED. Status is visible in GitHub; production application was not restarted.')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);p.add_argument('--repository',required=True);p.add_argument('--automatic',action='store_true');p.add_argument('--source-build',action='store_true');a=p.parse_args();install(a.root,a.repository,a.automatic,a.source_build)
