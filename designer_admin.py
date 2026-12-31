"""Fixed administrative operations; never print application environment values."""
import json
from pathlib import Path
import shutil
import sys
import time

from designer_delivery import atomic_json
from designer_runtime import Runtime, private_json

ROOT = Path('/var/lib/designer-delivery')


def status(root=ROOT):
    result = {'disk_free_bytes': shutil.disk_usage(root).free}
    config = root / 'delivery.json'
    if config.exists():
        value = json.loads(config.read_text())
        result.update(automatic=value.get('automatic', False), provider=value.get('provider'))
    for name in ('candidate-result', 'rehearsal-result', 'commission-result', 'delivery-result', 'last-result'):
        path = root / (name + '.json')
        if path.exists():
            result[name] = json.loads(path.read_text())
    if (root / 'active.json').exists():
        runtime = Runtime(root)
        result['active'] = runtime.active()
        try:
            runtime.health(runtime.active())
            result['health'] = 'healthy'
        except Exception as error:
            result['health'] = type(error).__name__
    return result


def rollback(root=ROOT):
    runtime = Runtime(root)
    previous_path = root / 'previous.json'
    if not previous_path.exists():
        raise ValueError('No previous instance')
    with runtime.lock():
        previous = json.loads(previous_path.read_text())
        current = runtime.active()
        runtime.health(previous)
        if runtime.busy():
            raise ValueError('Image processing is busy')
        runtime.control('pause')
        try:
            deadline = time.monotonic() + 120
            while runtime.control('status')['writes']:
                if time.monotonic() > deadline:
                    raise ValueError('Writes did not drain')
                time.sleep(.2)
            if runtime.busy():
                raise ValueError('Image processing is busy')
            private_json(root / 'active.json', previous)
            private_json(root / 'current.json', {'release': previous['release']})
            private_json(root / 'previous.json', current)
            runtime.health(previous)
            config = json.loads((root / 'delivery.json').read_text())
            config['automatic'] = False
            atomic_json(root / 'delivery.json', config)
            result = {'status': 'manual-rollback', 'commit': previous['commit'],
                      'automatic': False, 'data_preserved': True}
            atomic_json(root / 'delivery-result.json', result)
            return result
        finally:
            runtime.control('resume')


if __name__ == '__main__':
    action = sys.argv[1:]
    if action == ['status']:
        print(json.dumps(status(), indent=2))
    elif action == ['rollback']:
        import fcntl
        with (ROOT / 'delivery.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print(json.dumps(rollback()))
    else:
        raise SystemExit('Unsupported action')
