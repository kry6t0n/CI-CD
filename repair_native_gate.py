"""Install the omitted Excel gate without restarting the application or worker."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
from uuid import uuid4


def repair(root):
    root=Path(root).resolve();ops=root/'operations';source=Path(__file__).resolve().parent/'native_constructor_gate.py'
    if not source.is_file():raise ValueError('Run from a verified toolkit checkout')
    for name in ('constructor-running.json','constructor-pending.json','maintenance.json'):
        if (ops/name).exists():raise ValueError('Wait until the current attempt finishes')
    from operations_mail import redact
    from production_watchdog import save
    from operations_retention import lock
    with lock(root):
        path=ops/'integrity-baseline.json'
        baseline=json.loads(path.read_text(encoding='utf-8-sig'))
        target=ops/source.name;data=source.read_bytes();sha=hashlib.sha256(data).hexdigest()
        expected=baseline['supervisor']['files'].get(source.name)
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest()!=sha:
            raise ValueError('Existing Excel gate differs; review before replacing')
        if expected and expected['sha256']!=sha:raise ValueError('Approved gate differs')
        saved=ops/('gate-repair-'+uuid4().hex+'.json')
        save(saved,baseline)
        shutil.copyfile(source,target)
        baseline['supervisor']['files'][source.name]={'sha256':sha,'bytes':len(data),'text':redact(data.decode('utf-8'))}
        save(path,baseline)
    print('EXCEL_GATE_REPAIRED. Application and worker were not restarted.')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);a=p.parse_args();repair(a.root)
