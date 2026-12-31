"""Explicit updates of a fixed set of agent Python files from its trusted main branch."""
import base64
import json
import os
from pathlib import Path
import re
import tempfile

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


if __name__ == '__main__':
    root = Path('/var/lib/designer-delivery')
    tools = Path('/opt/designer-delivery/tools')
    os.environ['GH_CONFIG_DIR'] = str(root / 'auth')
    import fcntl
    with (root / 'delivery.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(json.dumps(update_tools(root, tools, GitHub('kry6t0n/CI-CD'))))
