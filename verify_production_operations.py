"""Read-only post-reboot confirmation; no restart, SQL access or mail sending."""
import argparse
from datetime import datetime,timezone
import json
from pathlib import Path
import subprocess

from production_watchdog import health,now


def verify(root):
    ops=Path(root)/'operations';cfg=json.loads((ops/'config.json').read_text(encoding='utf-8-sig'))
    status=json.loads((ops/'operations-status.json').read_text(encoding='utf-8'))
    task=json.loads(subprocess.check_output(['powershell.exe','-NoProfile','-NonInteractive','-File',str(ops/'inspect_operations_task.ps1'),'-TaskName',cfg['taskName']],text=True,encoding='utf-8',timeout=20))
    boot=datetime.fromisoformat(task['boot'].replace('Z','+00:00'))
    fresh=(datetime.now(timezone.utc)-datetime.fromisoformat(status['timeMoscow'])).total_seconds()<100
    active=json.loads((Path(root)/'active-production.json').read_text(encoding='utf-8'))
    probes=[]
    for p in ops.glob('excel-startup-*/excel-probe-report.json'):
        value=json.loads(p.read_text(encoding='utf-8'))
        if value.get('status')=='excel-background-probe-passed' and datetime.fromisoformat(value['timeMoscow'])>=boot:probes.append(value)
    healthy=health(active.get('frontendCommit',active['activeCommit']),runtime=active['activeRuntime'])
    rebooted=boot>datetime.fromisoformat(cfg['installedAt'])
    passed=rebooted and fresh and healthy and bool(probes) and task['startupTrigger'] and task['taskState']=='Running'
    return {'status':'post-reboot-verified' if passed else 'post-reboot-check-incomplete','timeMoscow':now(),
            'freshHeartbeat':fresh,'siteHealthy':healthy,'excelStartedAfterBoot':bool(probes),'rebootedAfterInstallation':rebooted,'task':task,
            'mail':status.get('mail'),'productionDataModified':False}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    try:report=verify(a.root)
    except Exception as error:report={'status':'post-reboot-check-failed','errorType':type(error).__name__,'productionDataModified':False}
    a.output.write_text(json.dumps(report,indent=2),encoding='utf-8');print(report['status'])
