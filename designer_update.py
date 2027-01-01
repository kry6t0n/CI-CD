"""Explicit updates of a fixed set of agent Python files from its trusted main branch."""
import base64
import json
import os
from pathlib import Path
import re
import tempfile
import subprocess

from designer_delivery import GitHub, atomic_json

FILES = ('designer_delivery.py', 'designer_source.py', 'designer_release.py',
         'designer_runtime.py', 'deploykit.py', 'designer_candidate.py',
         'designer_commission.py', 'designer_admin.py', 'designer_update.py')


def update_tools(root, tools, github):
    if root.resolve() != root or tools.resolve() != tools or not (root / 'delivery.json').is_file():
        raise ValueError('Unexpected agent directories')
    head = github.api('git/ref/heads/main')['object']['sha']
    if not re.fullmatch('[a-f0-9]{40}', head):
        raise ValueError('Invalid tool revision')
    metadata = github.api('commits/' + head)
    actor = metadata.get('committer') or {}
    if actor.get('login') == 'web-flow' and metadata.get('commit', {}).get('verification', {}).get('verified'):
        actor = metadata.get('author') or {}
    if actor.get('login', '').casefold() not in ('kry6t0n', 'lumitorus'):
        raise ValueError('Unapproved tool maintainer')
    prepared = {}
    for name in FILES:
        entry = github.api('contents/' + name + '?ref=' + head)
        if entry.get('type') != 'file' or entry.get('encoding') != 'base64':
            raise ValueError('Unexpected agent source')
        data = base64.b64decode(entry['content'])
        if len(data) > 1024**2:
            raise ValueError('Unexpected source size')
        compile(data, name, 'exec')
        prepared[name] = data
    # All downloads and syntax checks finish before changing any installed file.
    with tempfile.TemporaryDirectory(prefix='tool-update-', dir=root) as temporary:
        stage = Path(temporary)
        previous = {}
        for name, data in prepared.items():
            destination = tools / name
            if destination.is_symlink():
                raise ValueError('Unexpected tool link')
            previous[name] = destination.read_bytes() if destination.exists() else None
            (stage / name).write_bytes(data)
            (stage / name).chmod(0o600)
        changed = []
        try:
            for name in FILES:
                os.replace(stage / name, tools / name)
                changed.append(name)
        except Exception:
            for name in changed:
                if previous[name] is None:
                    (tools / name).unlink()
                else:
                    (tools / name).write_bytes(previous[name])
                    (tools / name).chmod(0o600)
            raise
    result = {'status': 'tools-updated', 'repository': github.repository, 'commit': head, 'files': list(FILES)}
    atomic_json(root / 'tool-update-result.json', result)
    return result


# Explicit one-time plan reviewed from the VM storage inventory.
STORAGE_CACHE_IDS = ('pc17bw3dgqb1z9hzsz34o3r5y', 'udh3k44buzq40o4ecn9jp24rl', 'pv4pyji79pnmu8rhzkz1qsolo', 'vmlwkveo5ozyhffai89xecfis', '5n8thcesliigqrtx3gfl3lfhv', 'jg2xeznjj5r9kdri3ps49tcal', 'otk79tm3fiofzua6lsemwkb2f', 'ln1ose7rdvmal5937um81cdg3', 'lz91x2h6eyht5x6bauvbtp8g2', 'k2hxviab1v8k4ooumfshepbsh', 'oenwo4pm40iyw2fp729de43ka')

def cleanup_reviewed_cache(root):
    receipt = root / 'storage-cleanup-reviewed-v1.json'
    if receipt.exists():
        return json.loads(receipt.read_text())
    from designer_runtime import Runtime, drift
    from designer_admin import persistent_summary
    runtime = Runtime(root)
    runtime.health(runtime.active())
    if drift(runtime) or runtime.busy():
        raise ValueError('Storage maintenance requires an idle healthy deployment')
    env = {**os.environ, 'DOCKER_CONFIG': str(root / 'docker-config'),
           'BUILDX_CONFIG': str(root / 'docker-config/buildx')}
    def command(*args):
        return subprocess.check_output(['docker', *args], env=env, text=True, timeout=180)
    before = persistent_summary(runtime.settings['mounts'])
    if any('error' in item for item in before.values()):
        raise ValueError('Persistent data could not be verified')
    images = set(command('image', 'ls', '--no-trunc', '--format={{.ID}}').splitlines())
    free_before = __import__('shutil').disk_usage(root).free
    removed = []
    for identity in STORAGE_CACHE_IDS:
        records = [json.loads(line) for line in command('buildx', 'du', '--format=json').splitlines() if line]
        record = next((item for item in records if item['ID'] == identity), None)
        if record is None:
            continue
        if not record.get('Reclaimable') or record.get('Shared'):
            raise ValueError('Reviewed cache became shared or in use')
        if record['Description'] not in ('[builder 2/3] COPY . .', '[source-tests 1/2] COPY . .',
                                         'mount / from exec /bin/sh -c npm run build'):
            raise ValueError('Unexpected cache description')
        command('buildx', 'prune', '--force', '--filter=id=' + identity)
        removed.append(identity)
    runtime.health(runtime.active())
    after = persistent_summary(runtime.settings['mounts'])
    if before != after or images != set(command('image', 'ls', '--no-trunc', '--format={{.ID}}').splitlines()):
        raise ValueError('Post-maintenance state requires review')
    result = {'status': 'reviewed-cache-cleaned', 'cache_ids': removed,
              'free_before': free_before, 'free_after': __import__('shutil').disk_usage(root).free,
              'persistent_data_unchanged': True, 'images_unchanged': True}
    atomic_json(receipt, result)
    return result


if __name__ == '__main__':
    root = Path('/var/lib/designer-delivery')
    tools = Path('/opt/designer-delivery/tools')
    os.environ['GH_CONFIG_DIR'] = str(root / 'auth')
    import fcntl
    with (root / 'delivery.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(json.dumps(update_tools(root, tools, GitHub('kry6t0n/CI-CD'))))
        print(json.dumps(cleanup_reviewed_cache(root)))
        from designer_commission import verify_live_delivery
        print(json.dumps(verify_live_delivery(root, tools)))
        from designer_source import verify_cache_age_guard
        print(json.dumps(verify_cache_age_guard(root)))
