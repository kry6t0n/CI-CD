"""Interactive Excel worker. The monitor owns request validation and GitHub reporting."""
import argparse
import json
from pathlib import Path
import time

from production_watchdog import save
from update_constructor_backend import update


def consume(root):
    ops = root / 'operations'
    pending = ops / 'constructor-pending.json'
    claimed = ops / 'constructor-running.json'
    if claimed.exists():
        raise RuntimeError('Previous attempt interrupted. Review the local report before resuming.')
    save(ops / 'constructor-worker.json', {'heartbeat': time.time()})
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
        report = update(root, Path(__file__).resolve().parent, request)
    save(ops / ('constructor-result-' + identity + '.json'),
         {'status': report['status'], 'commit': request['commit'], 'runId': request['runId']})
    claimed.unlink()
    print(report['status'], 'Keep this window open.', flush=True)


if __name__ == '__main__':
    import msvcrt
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True, type=Path)
    root = parser.parse_args().root.resolve()
    with (root / 'operations/constructor-worker.lock').open('a+b') as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        print('EXCEL_WORKER_READY. Waiting for GitHub requests. Keep this window open.', flush=True)
        while True:
            consume(root)
            time.sleep(3)
