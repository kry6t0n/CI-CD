"""Recover an owned worker attempt without replaying it or rolling back business data."""
import ctypes
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import time

from operations_mail import Outbox
from production_watchdog import save, health, ports_busy, Supervisor
from operations_integrity import inventory, compare
from application_rollout import digest, restore
from production_frontend_patch import replace_json


def interactive():
    if os.name!='nt':return False
    session=ctypes.c_ulong()
    return bool(ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(),ctypes.byref(session))) and session.value!=0


def restart(root,active):
    if not interactive():raise ValueError('Interactive Windows session required')
    if ports_busy():raise ValueError('Unrecognized occupied application ports')
    cfg=json.loads((root/'operations/config.json').read_text(encoding='utf-8-sig'))
    monitor=Supervisor({**cfg,'allowApplicationStart':True})
    monitor.start(active)
    if not health(active.get('frontendCommit',active['activeCommit']),runtime=active['activeRuntime']):
        raise ValueError('Restored application did not become healthy')
    if monitor.process:
        save(root/'active-production.json',{**active,'processId':monitor.process.pid})


def recover(root):
    root=Path(root).resolve();ops=root/'operations'
    running=ops/'constructor-running.json'
    request=json.loads(running.read_text(encoding='utf-8'))
    state=json.loads((ops/'delivery-state.json').read_text(encoding='utf-8-sig'))
    if state['runs'].get(str(request['runId']),{}).get('request')!=request:
        raise ValueError('Interrupted request identity mismatch')
    from constructor_worker import result_path
    result=result_path(ops,request)
    if result.exists():
        receipt=json.loads(result.read_text(encoding='utf-8'))
        if receipt.get('runId')==request['runId'] and receipt.get('commit')==request['commit']:
            if receipt.get('status') in ('application-production-updated','constructor-production-updated',
                                         'application-production-rolled-back','constructor-production-rolled-back'):
                active=json.loads((root/'active-production.json').read_text(encoding='utf-8-sig'))
                if not health(active.get('frontendCommit',active['activeCommit']),runtime=active['activeRuntime']):
                    raise ValueError('Interrupted receipt requires live health confirmation')
            running.unlink()
            return True
        raise ValueError('Interrupted receipt identity mismatch')
    checkpoint=json.loads((ops/'constructor-checkpoint.json').read_text(encoding='utf-8')) if (ops/'constructor-checkpoint.json').exists() else {}
    if checkpoint and any(checkpoint.get(k)!=request.get(k) for k in ('runId','commit','mode')):
        raise ValueError('Interrupted checkpoint identity mismatch')
    report=json.loads((ops/'constructor-update-report.json').read_text(encoding='utf-8')) if (ops/'constructor-update-report.json').exists() else {}
    active=json.loads((root/'active-production.json').read_text(encoding='utf-8-sig'))
    terminal=report.get('finished') and report.get('safeTerminal') and report.get('requestRunId')==request['runId'] and report.get('requestMode')==request['mode']
    if terminal:
        status=report['status']
        if status in ('application-production-updated','constructor-production-updated','application-production-rolled-back','constructor-production-rolled-back'):
            if not health(active.get('frontendCommit',active['activeCommit']),runtime=active['activeRuntime']):
                raise ValueError('Completed update no longer passes health checks')
    elif checkpoint.get('phase')=='cutover':
        work=Path(checkpoint['fileBackup'])
        if work.parent!=root or work.resolve()!=work or not re.fullmatch('constructor-update-[a-f0-9]{32}',work.name):
            raise ValueError('Unrecognized recovery snapshot')
        before=json.loads((work/'before.json').read_text(encoding='utf-8'))
        runtime=Path(before['active']['activeRuntime'])
        if str(runtime)!=checkpoint['runtime'] or runtime.resolve()!=runtime or not runtime.is_relative_to(root):
            raise ValueError('Recovery runtime mismatch')
        hashes=json.loads((work/'file-hashes.json').read_text(encoding='utf-8'))
        for name,expected in hashes.items():
            if PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts or ':' in name or '\\' in name:
                raise ValueError('Invalid recovery file')
            if expected is not None and digest(work/'before'/name)!=expected:
                raise ValueError('Recovery snapshot changed')
        if not interactive():raise ValueError('Interactive recovery required')
        # Only a launcher under this approved runtime can be stopped.
        current=json.loads((runtime/'deploy-cicd/frontend.json').read_text(encoding='utf-8'))
        replace_json(runtime/'deploy-cicd/frontend.json',{**current,'paused':True})
        save(ops/'maintenance.json',{'expires':time.time()+600,'attemptId':checkpoint['attemptId']})
        subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(ops/'backend_process_control.ps1'),
                        '-Runtime',str(runtime),'-OperationsDir',str(ops),'-Action','stop-if-owned'],check=True,capture_output=True,timeout=90)
        restore(runtime,work,hashes)
        replace_json(runtime/'deploy-cicd/frontend.json',before['pointer'])
        replace_json(root/'active-production.json',before['active'])
        replace_json(ops/'integrity-baseline.json',before['baseline'])
        restart(root,before['active'])
        status='application-production-rolled-back' if request['mode'].startswith('application-') else 'constructor-production-rolled-back'
        Outbox(ops).enqueue('rollback',str(request['runId'])+'-interrupted','Прерванное обновление восстановлено из проверенной копии файлов. Рабочая база, чаты и вложения не откатывались.')
    else:
        baseline=json.loads((ops/'integrity-baseline.json').read_text(encoding='utf-8-sig'))['active']
        if compare(baseline['files'],inventory(baseline['root'])) or not health(active.get('frontendCommit',active['activeCommit']),runtime=active['activeRuntime']):
            raise ValueError('Interrupted attempt requires recovery review')
        status='worker-request-expired'
    save(result,{'status':status,'commit':request['commit'],'runId':request['runId'],'mode':request['mode'],
                 'changedModules':report.get('changedModules',[]),'recovered':True})
    maintenance=ops/'maintenance.json'
    if maintenance.exists() and checkpoint and json.loads(maintenance.read_text()).get('attemptId')==checkpoint.get('attemptId'):
        maintenance.unlink()
    running.unlink()
    return True
