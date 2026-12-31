"""Persistent Docker runtime for the designer. Application rollback keeps live data."""
import contextlib
import difflib
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import time
from uuid import uuid4

from deploykit import Pilot, tree_digest, write_json
from designer_release import docker, inspect_image, load, package

MOUNTS = {'config': '/app/config', 'src-config': '/app/src/config',
          'enhancements': '/app/data/enhancements', 'backups': '/app/backups'}


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def http(port, route='/', payload=None, key=None, timeout=15):
    client = HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        headers = {'Content-Type': 'application/json'}
        if key:
            headers['X-Agent-Key'] = key
        client.request('POST' if payload is not None else 'GET', route,
                       json.dumps(payload).encode() if payload is not None else None, headers)
        response = client.getresponse()
        data = response.read()
        try:
            data = json.loads(data)
        except ValueError:
            pass
        return response.status, data
    finally:
        client.close()


def private_json(path, value):
    write_json(path, value)
    path.chmod(0o600)


def checked_root(root):
    root = Path(root).absolute()
    if root.resolve() != root or not (root / '.designer-agent').is_file():
        raise ValueError('Expected a commissioned designer agent directory')
    return root


class Busy(Exception):
    pass


class Runtime(Pilot):
    def __init__(self, root, alerts=None, before_switch=lambda: None):
        self.root = checked_root(root)
        self.settings = json.loads((self.root / 'config.json').read_text(encoding='utf-8'))
        self.config = {'project': 'designer-web', 'environment': self.settings['environment']}
        self.alerts = alerts
        self.before_switch = before_switch

    def active(self):
        return json.loads((self.root / 'active.json').read_text(encoding='utf-8'))

    @contextlib.contextmanager
    def lock(self):
        import fcntl
        with (self.root / 'deploy.lock').open('a') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def deploy(self, artifact):
        self.recover()
        # A previous completed transition must not affect recovery of this run.
        (self.root / 'transition.json').unlink(missing_ok=True)
        result = super().deploy(artifact)
        if result['status'] in ('success', 'rejected', 'rolled_back'):
            trial = self.root / 'runs' / (result['run'] + '-data')
            if trial.exists():
                shutil.rmtree(trial)
        if result['status'] == 'success':
            try:
                self.retire()
            except Exception as error:
                private_json(self.root / 'cleanup-result.json', {'status': 'deferred', 'reason': type(error).__name__})
        return result

    def retire(self):
        """Keep the active and previous live instances; never prune foreign Docker data."""
        keep = {self.active()['container']}
        previous = self.root / 'previous.json'
        if previous.exists():
            keep.add(json.loads(previous.read_text())['container'])
        for path in (self.root / 'instances').glob('*.json'):
            state = json.loads(path.read_text())
            if state['container'] not in keep:
                try:
                    self.stop(state)
                except subprocess.CalledProcessError:
                    pass
                path.unlink()
        # Snapshot archives retain data separately; staging copies are disposable.
        for name in MOUNTS:
            path = self.root / 'data' / name
            if path.exists():
                shutil.rmtree(path)
        backups = sorted((p for p in (self.root / 'backups').iterdir()
                          if p.is_dir() and len(p.name) == 32 and all(c in '0123456789abcdef' for c in p.name)),
                         key=lambda p: p.stat().st_mtime, reverse=True)
        for path in backups[2:]:
            shutil.rmtree(path)

    def control(self, action):
        config = json.loads((self.root / 'gateway.json').read_text(encoding='utf-8'))
        code, result = http(config['controlPort'], '/' + action, None if action == 'status' else {}, config['key'])
        if code != 200:
            raise ValueError('Gateway control unavailable')
        return result

    def busy(self):
        for path in Path(self.settings['mounts']['enhancements']).glob('*/job.json'):
            job = json.loads(path.read_text(encoding='utf-8'))
            if job.get('status') == 'processing':
                # A stale worker requires its lease to be resolved by the application.
                return True
        return False

    def inspect(self, identity):
        record = json.loads(docker('inspect', identity))[0]
        if record['Config'].get('Labels', {}).get('designer.agent') != self.settings['identity']:
            raise ValueError('Container is not owned by this designer agent')
        return record

    def start(self, release, data, live=False):
        metadata = json.loads((release / 'release.json').read_text(encoding='utf-8'))
        image = load(release, metadata['commit'])['image']
        env = self.root / 'shared/runtime.env'
        if not live:
            env = self.root / 'private-trial.env'
            env.write_text('IMAGE_GPU_TOKEN=' + secrets.token_hex(32) + '\nENHANCEMENT_DATA_DIR=/app/data/enhancements\nHOSTNAME=0.0.0.0\nPORT=3000\n', encoding='utf-8')
            env.chmod(0o600)
        port = free_port()
        args = ['run', '-d', '--label', 'designer.agent=' + self.settings['identity'],
                '--network', self.settings['network'], '--env-file', str(env),
                '--security-opt', 'no-new-privileges', '-p', f'127.0.0.1:{port}:3000']
        if live:
            args += ['--restart', 'unless-stopped']
        for name, target in MOUNTS.items():
            source = self.settings['mounts'][name] if live else str(data / name)
            args += ['--mount', f'type=bind,src={source},dst={target}']
        identity = docker(*args, image)
        state = {'container': identity, 'port': port, 'commit': metadata['commit'],
                 'image': image, 'release': release.name, 'legacy': metadata.get('legacy', False)}
        private_json(self.root / 'instances' / (release.name + '.json'), state)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                self.health(state)
                return state
            except Exception:
                time.sleep(.5)
        self.stop(state)
        raise ValueError('Designer container failed readiness')

    def health(self, state):
        inspected = self.inspect(state['container'])
        if not inspected['State']['Running'] or inspected['Image'] != state['image']:
            raise ValueError('Running container differs from release')
        code, body = http(state['port'], '/api/camera-views/load')
        if code != 200 or body.get('status') != 'success':
            raise ValueError('Designer camera API unavailable')
        if not state.get('legacy'):
            code, body = http(state['port'], '/release.json')
            if code != 200 or body.get('commit') != state['commit']:
                raise ValueError('Served revision differs from release')

    def stop(self, state):
        self.inspect(state['container'])
        docker('rm', '--force', state['container'])

    def snapshot(self):
        stage = self.root / 'data'
        for name, source in self.settings['mounts'].items():
            target = stage / name
            before = tree_digest(Path(source))
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(source, target)
            if tree_digest(target) != before or tree_digest(Path(source)) != before:
                raise ValueError('Persistent data changed during snapshot')

    def hook(self, action, release, run, data):
        record = self.root / 'instances' / (release.name + '.json')
        if action == 'quiesce':
            self.control('pause')
            deadline = time.monotonic() + 120
            while self.control('status')['writes']:
                if time.monotonic() > deadline:
                    raise ValueError('In-flight writes did not finish')
                time.sleep(.2)
            if self.busy():
                raise Busy('An image worker is processing a job')
        elif action == 'resume':
            self.control('resume')
        elif action == 'export_data':
            self.snapshot()
        elif action == 'verify_backup':
            for name, source in self.settings['mounts'].items():
                if tree_digest(data / name) != tree_digest(Path(source)):
                    raise ValueError('Restored snapshot differs from source')
        elif action == 'start_candidate':
            self.start(release, data)
        elif action in ('candidate_check', 'post_check', 'previous_check'):
            state = json.loads(record.read_text(encoding='utf-8'))
            self.health(state)
            code, result = http(state['port'], '/api/geometry/preview',
                                {'geometry': {'width': 24, 'length': 60, 'height': 8, 'sidewallHeight': 4}}, timeout=30)
            if code != 200 or result.get('status') != 'success':
                raise ValueError('Geometry readiness failed')
        elif action == 'switch':
            self.before_switch()
            previous = self.active()
            private_json(self.root / 'transition.json', {'previous': previous, 'candidate': release.name, 'run': run})
            private_json(self.root / 'previous.json', previous)
            self.stop(json.loads(record.read_text(encoding='utf-8')))
            current = self.start(release, data, live=True)
            private_json(self.root / 'active.json', current)
        elif action == 'stop_candidate':
            if record.exists():
                state = json.loads(record.read_text(encoding='utf-8'))
                if self.active()['container'] == state['container']:
                    previous = json.loads((self.root / 'previous.json').read_text())
                    self.health(previous)
                    # Route new reads back first, then drain reads still using the failed instance.
                    private_json(self.root / 'active.json', previous)
                    private_json(self.root / 'current.json', {'release': previous['release']})
                    deadline = time.monotonic() + 30
                    while self.control('status').get('upstreams', {}).get(str(state['port']), 0):
                        if time.monotonic() > deadline:
                            raise ValueError('Candidate reads did not drain')
                        time.sleep(.1)
                try:
                    self.stop(state)
                except subprocess.CalledProcessError:
                    pass
        elif action == 'rollback':
            previous = json.loads((self.root / 'previous.json').read_text(encoding='utf-8'))
            self.health(previous)
            private_json(self.root / 'active.json', previous)

    def notify(self, event):
        private_json(self.root / 'last-result.json', event)
        if event.get('failure') == 'Busy':
            return
        if self.alerts and event['status'] != 'success':
            kind = 'rollback' if event['status'] == 'rolled_back' else 'update-failed'
            self.alerts.enqueue(kind, event['run'], json.dumps(event, ensure_ascii=False))

    def recover(self):
        journal = self.root / 'journal.json'
        if not journal.exists():
            return 'ready'
        state = json.loads(journal.read_text(encoding='utf-8'))
        if state['status'] in ('success', 'rolled_back', 'rejected'):
            return 'ready'
        transition = self.root / 'transition.json'
        if not transition.exists():
            self.health(self.active())
            self.control('resume')
            state['status'] = 'rejected'
        else:
            previous = json.loads(transition.read_text(encoding='utf-8'))['previous']
            # Restarting the agent always returns to the last confirmed instance.
            self.health(previous)
            private_json(self.root / 'active.json', previous)
            private_json(self.root / 'current.json', {'release': previous['release']})
            self.control('resume')
            state['status'] = 'rolled_back'
        private_json(journal, state)
        if self.alerts:
            self.alerts.enqueue('rollback', state['run'], 'Interrupted update recovered. Application data was retained.')
        return state['status']


def source_baseline(source, paths):
    return {name: hashlib.sha256((Path(source) / name).read_bytes().replace(b'\r\n', b'\n')).hexdigest()
            if (Path(source) / name).is_file() else None for name in paths}


def drift(runtime):
    baseline = json.loads((runtime.root / 'shared/source-baseline.json').read_text(encoding='utf-8'))
    current = source_baseline(runtime.settings['source'], baseline)
    changed = [name for name in baseline if current[name] != baseline[name]]
    state = runtime.active()
    inspected = runtime.inspect(state['container'])
    if inspected['Image'] != state['image']:
        changed.append('running-image')
    actual_mounts = {mount['Destination']: mount for mount in inspected.get('Mounts', [])}
    verified_mounts = []
    for name, target in MOUNTS.items():
        mount = actual_mounts.get(target)
        if (not mount or mount.get('Type') != 'bind' or not mount.get('RW')
                or Path(mount['Source']).resolve() != Path(runtime.settings['mounts'][name]).resolve()):
            changed.append('mount:' + name)
        else:
            verified_mounts.append(target)
    for target in actual_mounts:
        if target.startswith('/app/') and target not in MOUNTS.values():
            changed.append('mount:unexpected:' + target)
    rows = docker('diff', state['container']).splitlines()
    caches = ('/app/.next/cache', '/app/node_modules/.cache')
    cache_activity = [cache for cache in caches if any(
        row[2:] == cache or row[2:].startswith(cache + '/') for row in rows)]
    for row in rows:
        path = row[2:]
        if not path.startswith('/app/'):
            continue
        if any(path == cache or path.startswith(cache + '/') for cache in caches):
            continue
        if any(path == target or path.startswith(target + '/') for target in verified_mounts):
            continue
        # Docker creates mount points and reports their parent directory metadata.
        # Ignore only those directories, after verifying the live bind sources.
        if row[:1] in ('A', 'C') and any(target.startswith(path + '/') for target in verified_mounts):
            continue
        if row[:1] == 'C' and any(cache.startswith(path + '/') for cache in cache_activity):
            continue
        changed.append(path)
    return sorted(set(changed))
