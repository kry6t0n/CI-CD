"""Interactive Excel worker. The monitor owns request validation and GitHub reporting."""
import argparse
import json
from pathlib import Path
import time
import os

from production_watchdog import save
from update_constructor_backend import update


def ensure_application(root):
    from constructor_recovery import interactive,restart
    from production_watchdog import health,ports_busy
    ops=root/'operations'
    if any((ops/name).exists() for name in ('maintenance.json','constructor-running.json','constructor-pending.json')):return
    active=json.loads((root/'active-production.json').read_text(encoding='utf-8-sig'))
    if health(active.get('frontendCommit',active['activeCommit']),runtime=active['activeRuntime']):return
    if not ports_busy() and interactive():restart(root,active)


def result_path(ops, request):
    suffix = '-'+request['mode'] if request.get('automatic') else ''
    return ops / ('constructor-result-'+str(request['runId'])+suffix+'.json')


def consume(root):
    ops = root / 'operations'
    pending = ops / 'constructor-pending.json'
    claimed = ops / 'constructor-running.json'
    if claimed.exists():
        from constructor_recovery import recover
        try:recover(root)
        except Exception as error:raise RuntimeError('Interrupted attempt could not be recovered safely') from error
        return
    save(ops / 'constructor-worker.json', {'heartbeat': time.time(),'processId':os.getpid()})
    try:
        pending.rename(claimed)
    except FileNotFoundError:
        return
    request = json.loads(claimed.read_text(encoding='utf-8'))
    identity = str(request['runId'])
    state = json.loads((ops / 'delivery-state.json').read_text(encoding='utf-8'))
    if state['runs'].get(identity, {}).get('request') != request:
        raise ValueError('Unrecognized request')
    if time.time() > request['expires']:
        report = {'status': 'worker-request-expired'}
    else:
        print('GitHub run', identity, request['mode'], flush=True)
        from operations_retention import lock
        with lock(root):
            report = update(root, Path(__file__).resolve().parent, request)
    save(result_path(ops, request),
         {'status': report['status'], 'commit': request['commit'], 'runId': request['runId'],
          'mode': request['mode'], 'changedModules': report.get('changedModules', [])})
    claimed.unlink()
    print(report['status'], 'Keep this window open.', flush=True)


if __name__ == '__main__':
    import sys
    if sys.stdout is None:sys.stdout=open(os.devnull,'w')
    if sys.stderr is None:sys.stderr=open(os.devnull,'w')
    import msvcrt
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path)
    parser.add_argument('--probe', type=Path)
    args=parser.parse_args()
    if args.probe:
        from production_watchdog import probe_excel
        raise SystemExit(0 if probe_excel(args.probe) else 1)
    if not args.root:parser.error('--root is required')
    root = args.root.resolve()
    with (root / 'operations/constructor-worker.lock').open('a+b') as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        print('EXCEL_WORKER_READY. Waiting for GitHub requests.', flush=True)
        next_health=0
        while True:
            consume(root)
            if time.time()>=next_health:
                next_health=time.time()+30
                ensure_application(root)
            time.sleep(3)
