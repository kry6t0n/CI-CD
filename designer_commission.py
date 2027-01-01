"""Commission local source delivery after an isolated rollback rehearsal."""
import argparse
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import threading
import time

from deploykit import tree_digest
from designer_candidate import verify_candidate
from designer_delivery import GitHub, atomic_json
from designer_release import docker, load, package_local, verify
from designer_runtime import Runtime, MOUNTS, free_port, http, private_json, source_baseline


def wait_gateway(port, commit):
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        try:
            code, result = http(port, '/__release')
            if code == 200 and result.get('commit') == commit:
                return
        except OSError:
            pass
        time.sleep(.5)
    raise ValueError('Gateway did not serve the expected revision')


def gateway_args(root, tools, image, name):
    return ['run', '--rm', '--name', name, '--label', 'designer.gateway=true',
            '--network', 'host', '--read-only', '--cap-drop', 'ALL',
            '--security-opt', 'no-new-privileges', '--log-driver', 'local',
            '--log-opt', 'max-size=5m', '--log-opt', 'max-file=2',
            '--mount', f'type=bind,src={tools},dst=/tools,readonly',
            '--mount', f'type=bind,src={root},dst=/state,readonly',
            '--entrypoint', 'node', image, '/tools/designer_gateway.cjs', '/state']


def initialize(root, settings):
    for folder in ('instances', 'releases', 'incoming', 'runs', 'data', 'shared', 'backups', 'outbox'):
        (root / folder).mkdir(exist_ok=True, mode=0o700)
    (root / '.designer-agent').touch(mode=0o600)
    private_json(root / 'config.json', settings)


def isolated_rehearsal(parent, bundle, tools, mounts, network):
    metadata = load(bundle)
    with tempfile.TemporaryDirectory(prefix='rehearsal-', dir=parent) as temporary:
        root = Path(temporary)
        identity = 'rehearsal-' + secrets.token_hex(8)
        live = root / 'live'
        live.mkdir()
        for name in MOUNTS:
            target = live / name
            if name in ('config', 'src-config'):
                shutil.copytree(mounts[name], target)
            else:
                target.mkdir()
        for name in ('backups', 'enhancements'):
            (live / name / 'preserve-verification.txt').write_text(secrets.token_hex(16))
        initialize(root, {'environment': 'test', 'identity': identity, 'network': network,
                          'mounts': {name: str(live / name) for name in MOUNTS}})
        (root / 'shared/runtime.env').write_text('IMAGE_GPU_TOKEN=' + secrets.token_hex(32) +
            '\nENHANCEMENT_DATA_DIR=/app/data/enhancements\nHOSTNAME=0.0.0.0\nPORT=3000\n')
        public_port = free_port()
        private_json(root / 'gateway.json', {'port': public_port, 'host': '127.0.0.1',
                                            'controlPort': free_port(), 'key': secrets.token_hex(32)})
        class Rehearsal(Runtime):
            fault = None

            def hook(self, action, release, run, data):
                if action == self.fault:
                    raise ValueError('Deliberate isolated rehearsal failure')
                return super().hook(action, release, run, data)

        runtime = Rehearsal(root)
        shutil.copytree(bundle, root / 'releases/old')
        shutil.copytree(bundle, root / 'incoming/new')
        gateway = None
        try:
            previous = runtime.start(root / 'releases/old', live, live=True)
            private_json(root / 'active.json', previous)
            private_json(root / 'current.json', {'release': 'old'})
            # Docker options precede the image; append -d immediately after run.
            args = gateway_args(root, tools, metadata['image'], identity)
            args.insert(1, '-d')
            gateway = docker(*args)
            wait_gateway(public_port, metadata['commit'])
            checks = []
            for fault, expected in ((None, 'success'), ('candidate_check', 'rejected'), ('post_check', 'rolled_back')):
                runtime.fault = fault
                before = runtime.active()
                marker = live / 'config/rehearsal-preserve.json'
                marker.write_text(json.dumps({'nonce': secrets.token_hex(8)}))
                marker_bytes = marker.read_bytes()
                preserved = tree_digest(live)
                errors = []
                done = threading.Event()
                def monitor():
                    while not done.is_set():
                        try:
                            code, result = http(public_port, '/api/camera-views/load', timeout=10)
                            if code != 200 or result.get('status') != 'success':
                                errors.append(code)
                        except Exception as error:
                            errors.append(type(error).__name__)
                        done.wait(.1)
                watcher = threading.Thread(target=monitor, daemon=True)
                watcher.start()
                try:
                    outcome = runtime.deploy(root / 'incoming/new')
                finally:
                    done.set()
                    watcher.join(timeout=15)
                if outcome['status'] != expected or errors or tree_digest(live) != preserved:
                    raise ValueError('Isolated deployment/rollback rehearsal failed: ' + json.dumps({
                        **outcome, 'expected': expected, 'http_errors': errors,
                        'data_preserved': marker.read_bytes() == marker_bytes}))
                if fault and runtime.active()['container'] != before['container']:
                    raise ValueError('Rollback did not restore the confirmed instance')
                runtime.health(runtime.active())
                if runtime.control('status')['paused']:
                    raise ValueError('Writes remained paused after rehearsal')
                checks.append({'scenario': fault or 'update', 'status': expected, 'http_errors': len(errors),
                               'data_preserved': True})
            return checks
        finally:
            if gateway:
                docker('rm', '--force', gateway)
            owned = docker('ps', '-aq', '--filter', 'label=designer.agent=' + identity).split()
            for container in owned:
                docker('rm', '--force', container)


def compact_bundle(root, bundle):
    metadata = verify(bundle)
    if metadata['schema'] != 1:
        return metadata
    compact = {'schema': 2, 'project': metadata['project'], 'commit': metadata['commit'],
               'image': metadata['image'], 'local_only': True}
    # Pin the tested image before dropping its redundant export.
    docker('tag', metadata['image'], 'designer-source:' + metadata['commit'])
    atomic_json(bundle / 'release.json', compact)
    receipt = json.loads((root / 'source-receipts.json').read_text())
    receipt[metadata['commit']] = hashlib.sha256((bundle / 'release.json').read_bytes()).hexdigest()
    atomic_json(root / 'source-receipts.json', receipt)
    (bundle / 'image.tar.gz').unlink()
    return verify(bundle)


def verify_live_delivery(root, tools):
    """Explicit one-time acceptance: isolated failures, live rollback and return."""
    receipt = root / 'full-cicd-verification-v2.json'
    if receipt.exists():
        baseline = root / 'acceptance-backup-baseline.json'
        current = tree_digest(root / 'backups')
        if not baseline.exists():
            private_json(baseline, current)
        saved = json.loads(baseline.read_text())
        if any(current.get(name) != digest for name, digest in saved.items()):
            raise ValueError('An existing backup changed or disappeared')
        return json.loads(receipt.read_text())
    from designer_admin import rollback, persistent_summary
    from designer_source import maintain_build_cache
    runtime = Runtime(root)
    original = runtime.active()
    runtime.health(original)
    if runtime.busy():
        raise ValueError('Wait for image jobs before acceptance')
    before = persistent_summary(runtime.settings['mounts'])
    backup_before = tree_digest(root / 'backups')
    if not (root / 'acceptance-backup-baseline.json').exists():
        private_json(root / 'acceptance-backup-baseline.json', backup_before)
    config = json.loads((root / 'delivery.json').read_text())
    previous = json.loads((root / 'previous.json').read_text())
    print('Running isolated update, rejection and rollback with preserved test data.', flush=True)
    scenarios = isolated_rehearsal(root, root / 'incoming' / original['commit'],
                                    tools, runtime.settings['mounts'], runtime.settings['network'])
    print('Checking actual cache maintenance without weakening retention.', flush=True)
    cache = maintain_build_cache(root, force=True)
    errors = []
    done = threading.Event()
    def monitor():
        while not done.is_set():
            try:
                code, body = http(3000, '/api/camera-views/load')
                if code != 200 or body.get('status') != 'success':
                    errors.append(code)
            except Exception as error:
                errors.append(type(error).__name__)
            done.wait(.1)
    watcher = threading.Thread(target=monitor, daemon=True)
    watcher.start()
    try:
        print('Verifying live rollback and return to the original confirmed instance.', flush=True)
        rolled = rollback(root)
        wait_gateway(3000, previous['commit'])
        if persistent_summary(runtime.settings['mounts']) != before:
            raise ValueError('Persistent data differed after rollback')
        restored = rollback(root)
        wait_gateway(3000, original['commit'])
        runtime.health(original)
        if runtime.active() != original:
            raise ValueError('Original instance was not restored')
    finally:
        # Restore automation only after the original instance is healthy again.
        runtime.health(original)
        private_json(root / 'active.json', original)
        private_json(root / 'current.json', {'release': original['release']})
        private_json(root / 'previous.json', previous)
        atomic_json(root / 'delivery.json', config)
        runtime.control('resume')
        done.set()
        watcher.join(timeout=20)
    after = persistent_summary(runtime.settings['mounts'])
    backups_after = tree_digest(root / 'backups')
    if before != after or backup_before != backups_after or errors:
        raise ValueError('Acceptance detected data, backup or HTTP differences')
    result = {'status': 'passed', 'original_commit': original['commit'],
              'rollback_commit': rolled['commit'], 'restored_commit': restored['commit'],
              'isolated_scenarios': scenarios, 'cache_check': cache,
              'live_read_errors': errors, 'persistent_data_unchanged': True,
              'agent_backups_unchanged': True, 'automatic_restored': config['automatic']}
    atomic_json(receipt, result)
    atomic_json(root / 'delivery-result.json', {'status': 'rollback-verified-restored',
        'commit': original['commit'], 'automatic': config['automatic'], 'data_preserved': True})
    return result


def commission(root, tools, expected_image):
    root, tools = Path(root), Path(tools)
    config = json.loads((root / 'delivery.json').read_text())
    if config.get('automatic') or (root / 'commission-result.json').exists():
        runtime = Runtime(root)
        runtime.health(runtime.active())
        return {'status': 'already-commissioned', 'commit': runtime.active()['commit'],
                'automatic': config.get('automatic', False)}
    verify_candidate(root)
    report = json.loads((root / 'candidate-result.json').read_text())
    head = GitHub(config['repository']).api('git/ref/heads/main')['object']['sha']
    original = json.loads(docker('inspect', 'easy-designer-kts'))[0]
    if original['Image'] != expected_image or original['Image'] != report['production_image']:
        raise ValueError('Production image changed before commissioning')
    if original['State'].get('Health', {}).get('Status') != 'healthy':
        raise ValueError('Production is not healthy')
    if head != report['commit']:
        raise ValueError('Main changed after candidate checks')
    mounts_by_target = {row['Destination']: row['Source'] for row in original['Mounts']}
    mounts = {name: mounts_by_target[target] for name, target in MOUNTS.items()}
    network = 'easy_designer_easy_default'
    if network not in original['NetworkSettings']['Networks']:
        raise ValueError('Unexpected production network')
    bindings = original['HostConfig']['PortBindings'].get('3000/tcp', [])
    if not bindings or any(row['HostPort'] != '3000' for row in bindings):
        raise ValueError('Unexpected public port')
    bundle = root / 'incoming' / head
    metadata = compact_bundle(root, bundle)
    print('Rehearsing update, candidate rejection and rollback with isolated data.', flush=True)
    rehearsed = isolated_rehearsal(root, bundle, tools, mounts, network)
    atomic_json(root / 'rehearsal-result.json', {'status': 'passed', 'commit': head, 'checks': rehearsed})
    source = '/home/lumitorus/easy_designer_easy'
    initialize(root, {'environment': 'production', 'identity': secrets.token_hex(16),
                      'source': source, 'network': network, 'mounts': mounts})
    settings = Runtime(root)
    if settings.busy():
        raise ValueError('Image processing is busy; commissioning deferred')
    environment = dict(item.split('=', 1) for item in original['Config']['Env'])
    environment.update(HOSTNAME='0.0.0.0', PORT='3000', ENHANCEMENT_DATA_DIR='/app/data/enhancements')
    if any('\n' in value or '\r' in value for value in environment.values()):
        raise ValueError('Multiline environment is not supported')
    env = root / 'shared/runtime.env'
    env.write_text(''.join(key + '=' + value + '\n' for key, value in environment.items()))
    env.chmod(0o600)
    tree = GitHub(config['repository']).api('git/trees/' + head + '?recursive=1')
    if tree.get('truncated'):
        raise ValueError('Source inventory was truncated')
    tracked = [item['path'] for item in tree['tree'] if item['type'] == 'blob']
    paths = [name for name in tracked if name and not name.startswith(
        ('.env', 'src/config/', 'config/', 'data/', 'backups/'))]
    private_json(root / 'shared/source-baseline.json', source_baseline(source, paths))
    legacy_release = root / 'releases/legacy'
    if legacy_release.exists():
        raise ValueError('Previous commissioning state needs inspection')
    legacy = package_local(original['Image'], '0' * 40, legacy_release)
    legacy['legacy'] = True
    private_json(legacy_release / 'release.json', legacy)
    docker('tag', original['Image'], 'designer-delivery:legacy-backup')
    private_json(root / 'gateway.json', {'port': 3000, 'host': '0.0.0.0',
                                        'controlPort': free_port(), 'key': secrets.token_hex(32)})
    args = gateway_args(root, tools, metadata['image'], 'designer-delivery-gateway')
    unit = ('[Unit]\nDescription=Designer stable HTTP gateway\nRequires=docker.service\nAfter=docker.service network-online.target\n'
            '[Service]\nType=simple\nExecStart=/usr/bin/docker ' + ' '.join(args) + '\n'
            'ExecStop=/usr/bin/docker stop --time 10 designer-delivery-gateway\n'
            'Restart=on-failure\nRestartSec=3\nTimeoutStopSec=30\n[Install]\nWantedBy=multi-user.target\n')
    Path('/etc/systemd/system/designer-gateway.service').write_text(unit)
    subprocess.run(['systemctl', 'daemon-reload'], check=True)
    stopped = False
    try:
        # Retain the original Compose container as a fallback; never remove it.
        old = settings.start(legacy_release, root / 'data', live=True)
        private_json(root / 'active.json', old)
        private_json(root / 'current.json', {'release': 'legacy'})
        docker('stop', '--time', '60', original['Id'])
        stopped = True
        subprocess.run(['systemctl', 'start', 'designer-gateway.service'], check=True)
        wait_gateway(3000, '0' * 40)
        def recheck_head():
            if GitHub(config['repository']).api('git/ref/heads/main')['object']['sha'] != head:
                raise ValueError('Main changed before the first switch')
        settings.before_switch = recheck_head
        result = settings.deploy(bundle)
        if result['status'] != 'success':
            raise ValueError('Initial deployment did not pass: ' + result['status'])
        wait_gateway(3000, head)
        settings.health(settings.active())
        # The dependency layers have already been built; no local image export is needed.
        config.update(automatic=True, provider='linux-source', minimum_build_free_bytes=4 * 1024**3)
        atomic_json(root / 'delivery.json', config)
        subprocess.run(['systemctl', 'enable', '--now', 'designer-gateway.service', 'designer-delivery.timer'], check=True)
        final = {'status': 'commissioned', 'commit': head, 'image': metadata['image'],
                 'legacy_container': original['Id'], 'automatic': True, 'actions_required': False,
                 'rehearsal': rehearsed}
        atomic_json(root / 'commission-result.json', final)
        return final
    except Exception:
        subprocess.run(['systemctl', 'disable', '--now', 'designer-delivery.timer'], check=False)
        subprocess.run(['systemctl', 'stop', 'designer-gateway.service'], check=False)
        for container in docker('ps', '-aq', '--filter', 'label=designer.agent=' + settings.settings['identity']).split():
            docker('rm', '--force', container)
        if stopped:
            docker('start', original['Id'])
        config['automatic'] = False
        atomic_json(root / 'delivery.json', config)
        # Preserve evidence without leaving a stale transition for a later retry.
        failure = root / ('bootstrap-failed-' + secrets.token_hex(8))
        failure.mkdir(mode=0o700)
        for name in ('active.json', 'current.json', 'previous.json', 'journal.json', 'transition.json'):
            path = root / name
            if path.exists():
                path.rename(failure / name)
        if legacy_release.exists():
            legacy_release.rename(failure / 'legacy-release')
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--tools', type=Path, required=True)
    parser.add_argument('--expected-image', required=True)
    args = parser.parse_args()
    import fcntl
    with (args.root / 'delivery.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(json.dumps(commission(args.root, args.tools, args.expected_image)), flush=True)
