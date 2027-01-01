"""Fixed administrative operations; never print application environment values."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import time

from designer_delivery import atomic_json
from designer_runtime import Runtime, drift, private_json
from deploykit import tree_digest

ROOT = Path('/var/lib/designer-delivery')


def persistent_summary(mounts):
    """Return counts and aggregate hashes, never filenames or file contents."""
    result = {}
    for name in ('config', 'src-config', 'enhancements', 'backups'):
        try:
            root = Path(mounts[name])
            if not root.is_dir() or root.is_symlink():
                raise ValueError('Persistent directory unavailable')
            files = tree_digest(root)
            digest = hashlib.sha256(json.dumps(files, sort_keys=True,
                                               separators=(',', ':')).encode()).hexdigest()
            result[name] = {'files': len(files), 'sha256': digest}
        except Exception as error:
            result[name] = {'error': type(error).__name__}
    return result


def status(root=ROOT):
    result = {'disk_free_bytes': shutil.disk_usage(root).free}
    config = root / 'delivery.json'
    if config.exists():
        value = json.loads(config.read_text())
        result.update(automatic=value.get('automatic', False), provider=value.get('provider'))
    for name in ('candidate-result', 'rehearsal-result', 'commission-result', 'delivery-result', 'last-result', 'tool-update-result', 'storage-cleanup-reviewed-v1', 'automatic-cache-cleanup', 'full-cicd-verification-v1', 'full-cicd-verification-v2', 'cache-age-guard'):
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
        result['persistent_data'] = persistent_summary(runtime.settings['mounts'])
        result['agent_backups'] = persistent_summary({name: str(root / 'backups')
            for name in ('config', 'src-config', 'enhancements', 'backups')})['backups']
        baseline = root / 'acceptance-backup-baseline.json'
        if baseline.exists():
            saved = json.loads(baseline.read_text())
            current = tree_digest(root / 'backups')
            result['protected_agent_backups'] = {'files': len(saved),
                'unchanged': all(current.get(name) == digest for name, digest in saved.items())}
        try:
            result['production_drift'] = drift(runtime)
        except Exception as error:
            result['production_drift_error'] = type(error).__name__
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
