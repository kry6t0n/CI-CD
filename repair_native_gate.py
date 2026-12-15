"""Install the omitted Excel gate without restarting the application or worker."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import urllib.request
from uuid import uuid4


def repair(root):
    root=Path(root).resolve();ops=root/'operations'
    sys.path.insert(0,str(ops))
    url='https://raw.githubusercontent.com/kry6t0n/CI-CD/b7f27e6a32159d6c6457fbe916f8d866eb26dfc3/native_constructor_gate.py'
    with urllib.request.urlopen(url,timeout=30) as response:data=response.read()
    if hashlib.sha256(data).hexdigest()!='328ccc71ef9d0e389de7af45681d82545b87a4c8697bd80de889b679774bd15e':
        raise ValueError('Downloaded Excel gate checksum mismatch')
    compile(data,'native_constructor_gate.py','exec')
    for name in ('constructor-running.json','constructor-pending.json','maintenance.json'):
        if (ops/name).exists():raise ValueError('Wait until the current attempt finishes')
    from operations_mail import redact
    from production_watchdog import save
    from operations_retention import lock
    with lock(root):
        path=ops/'integrity-baseline.json'
        baseline=json.loads(path.read_text(encoding='utf-8-sig'))
        name='native_constructor_gate.py';target=ops/name;sha=hashlib.sha256(data).hexdigest()
        expected=baseline['supervisor']['files'].get(name)
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest()!=sha:
            raise ValueError('Existing Excel gate differs; review before replacing')
        if expected and expected['sha256']!=sha:raise ValueError('Approved gate differs')
        saved=ops/('gate-repair-'+uuid4().hex+'.json')
        save(saved,baseline)
        target.write_bytes(data)
        baseline['supervisor']['files'][name]={'sha256':sha,'bytes':len(data),'text':redact(data.decode('utf-8'))}
        save(path,baseline)
    print('EXCEL_GATE_REPAIRED. Application and worker were not restarted.')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);a=p.parse_args();repair(a.root)
