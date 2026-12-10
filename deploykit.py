"""Test-only release controller. No production deployment is enabled."""
import argparse
import contextlib
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.request
from urllib.parse import urlparse
from uuid import uuid4


def write_json(path, value):
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    with temporary.open('w', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def tree_digest(root):
    result = {}
    for path in sorted(root.rglob('*')):
        info = path.lstat()
        if path.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('Links and Windows reparse points are forbidden')
        if path.is_file():
            result[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        elif not path.is_dir():
            raise ValueError('Only regular files and directories are supported')
    return result


SQLITE_SUFFIXES = ('.db', '.sqlite', '.sqlite3')

def sqlite_sidecar(name):
    return any(name.endswith(suffix + tail) for suffix in SQLITE_SUFFIXES for tail in ('-wal','-shm'))

def snapshot_manifest(root):
    """Use SQLite backup-API exports, never a live database/WAL file copy."""
    result={}
    for path in sorted(root.rglob('*')):
        if sqlite_sidecar(path.name):
            continue
        if path.is_symlink() or getattr(path.lstat(),'st_file_attributes',0)&0x400:
            raise ValueError('Links are forbidden in backup data')
        if not path.is_file():
            continue
        source=path
        if path.suffix in SQLITE_SUFFIXES:
            source=path.with_suffix(path.suffix+'.backup')
            if not source.is_file():
                raise ValueError('A consistent SQLite backup-API export is required')
        result[path.relative_to(root).as_posix()]=hashlib.sha256(source.read_bytes()).hexdigest()
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def local_request(url, data=None, timeout=3):
    parsed = urlparse(url)
    if parsed.scheme != 'http' or not parsed.hostname or not ipaddress.ip_address(parsed.hostname).is_loopback:
        raise ValueError('Pilot permits HTTP only on numeric loopback addresses')
    if parsed.username or parsed.password:
        raise ValueError('Credentials in URL are forbidden')
    request = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
    with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open(request, timeout=timeout) as response:
        return json.load(response)


class Pilot:
    def __init__(self, root):
        raw = Path(root).absolute()
        if not raw.is_dir() or raw.is_symlink() or raw.resolve() != raw:
            raise ValueError('Expected a real, existing pilot directory')
        self.root = raw.resolve()
        config_path = self.root / 'project.json'
        self.config = json.loads(config_path.read_text(encoding='utf-8'))
        if self.config.get('environment') != 'test' or not (self.root / '.deploykit-test-only').is_file():
            raise ValueError('Production is disabled: a test profile and marker are required')
        for folder in ('releases', 'data', 'shared', 'backups', 'outbox', 'runs'):
            path = self.root / folder
            path.mkdir(exist_ok=True)
            if path.resolve() != path or path.is_symlink():
                raise ValueError('Pilot paths must stay inside the workspace')

    @contextlib.contextmanager
    def lock(self):
        path = self.root / 'deploy.lock'
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(descriptor, str(os.getpid()).encode())
            yield
        finally:
            os.close(descriptor)
            path.unlink()

    def hook(self, name, release, run, data):
        command = self.config.get('hooks', {}).get(name)
        if not isinstance(command, list) or not command or not all(isinstance(s, str) for s in command):
            raise ValueError('Missing command: ' + name)
        # Do not inherit host DB credentials, SMTP, SSH agent or cloud tokens.
        env = {k: v for k, v in os.environ.items() if k.upper() in
               ('PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'HOME', 'LANG')}
        env.update(DEPLOY_ROOT=str(self.root), DEPLOY_RELEASE=str(release),
                   DEPLOY_RUN=str(run), DEPLOY_DATA=str(data), DEPLOY_ENV='test',
                   PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')
        with (self.root / 'runs' / (run + '.log')).open('ab') as log:
            log.write(('\nHOOK ' + name + '\n').encode())
            subprocess.run(command, cwd=self.root, env=env, stdout=log, stderr=log,
                           check=True, timeout=self.config.get('hook_timeouts', {}).get(name, self.config.get('hook_timeout', 20)),
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))

    def notify(self, event):
        path = self.root / 'outbox' / (event['run'] + '.json')
        write_json(path, {**event, 'delivered': False})
        self.flush_notifications()

    def flush_notifications(self):
        url = self.config.get('notification_url')
        if not url:
            return  # Durable local outbox; no external mail/message is sent.
        for path in (self.root / 'outbox').glob('*.json'):
            event = json.loads(path.read_text(encoding='utf-8'))
            if event['delivered']:
                continue
            try:
                result = local_request(url, json.dumps(event).encode())
                if result.get('accepted') is not True:
                    continue
                event['delivered'] = True
                write_json(path, event)
            except Exception:
                pass  # Keep pending; failure never invalidates a successful rollback.

    def restore_snapshot(self, run, destination):
        if not re.fullmatch(r'[a-f0-9]{32}', run):
            raise ValueError('Invalid backup ID')
        with self.lock():
            backup = self.root / 'backups' / run
            manifest = json.loads((backup / 'manifest.json').read_text(encoding='utf-8'))
            if any(tree_digest(backup / name) != manifest[name] for name in ('data', 'release', 'shared')):
                raise ValueError('Backup integrity check failed')
            target = self.root / 'restored' / destination
            if not re.fullmatch(r'[a-zA-Z0-9_-]+', destination) or target.exists():
                raise ValueError('Use a new restore directory name')
            target.parent.mkdir(exist_ok=True)
            if target.parent.resolve() != target.parent:
                raise ValueError('Unsafe restore path')
            shutil.copytree(backup, target)
            if any(tree_digest(target / name) != manifest[name] for name in ('data', 'release', 'shared')):
                raise ValueError('Restored copy integrity check failed')
            return target  # Never overwrite live data automatically.

    def deploy(self, artifact):
        artifact = Path(artifact).resolve()
        if not artifact.is_dir() or not artifact.is_relative_to(self.root / 'incoming'):
            raise ValueError('Artifact must be inside pilot/incoming')
        with self.lock():
            current_path = self.root / 'current.json'
            previous = json.loads(current_path.read_text(encoding='utf-8'))
            old = self.root / 'releases' / previous['release']
            if not old.is_dir() or old.resolve().parent != self.root / 'releases':
                raise ValueError('Invalid previous release')
            # A crash requires explicit operator recovery; never guess state.
            journal_path = self.root / 'journal.json'
            if journal_path.exists():
                prior = json.loads(journal_path.read_text(encoding='utf-8'))
                if prior['status'] not in ('success', 'rolled_back', 'rejected'):
                    raise ValueError('Incomplete deployment: manual recovery is required')
            run = uuid4().hex
            candidate = self.root / 'releases' / run
            data = self.root / 'data'
            trial = self.root / 'runs' / (run + '-data')
            journal = {'run': run, 'previous': previous['release'], 'candidate': run, 'status': 'preparing'}
            paused = False
            switched = False

            def phase(status):
                journal['status'] = status
                write_json(journal_path, journal)

            try:
                phase('preparing')
                digest = tree_digest(artifact)
                shutil.copytree(artifact, candidate)
                if tree_digest(candidate) != digest:
                    raise ValueError('Artifact integrity check failed')
                # Set before call: failed quiesce may have partially paused writes.
                paused = True
                self.hook('quiesce', old, run, data)
                phase('backing_up')
                self.hook('export_data', old, run, data)
                backup = self.root / 'backups' / run
                backup.mkdir()
                before_data = snapshot_manifest(data)
                before_release = tree_digest(old)
                before_shared = tree_digest(self.root / 'shared')
                shutil.copytree(data, backup / 'data', ignore=lambda folder,names:[
                    name for name in names if sqlite_sidecar(name) or Path(name).suffix in SQLITE_SUFFIXES])
                for exported in (backup/'data').rglob('*.backup'):
                    original=exported.with_suffix('')
                    if original.suffix in SQLITE_SUFFIXES:
                        shutil.copy2(exported,original)
                shutil.copytree(old, backup / 'release')
                shutil.copytree(self.root / 'shared', backup / 'shared')
                if snapshot_manifest(data) != before_data or tree_digest(backup / 'data') != before_data or tree_digest(backup / 'release') != before_release or tree_digest(backup / 'shared') != before_shared or tree_digest(self.root / 'shared') != before_shared:
                    raise ValueError('Backup changed during copy or failed verification')
                write_json(backup / 'manifest.json', {'data': before_data, 'release': before_release, 'shared': before_shared, 'previous': previous})
                self.hook('verify_backup', old, run, backup / 'data')
                if tree_digest(backup/'data') != before_data or tree_digest(backup/'release') != before_release or tree_digest(backup/'shared') != before_shared:
                    raise ValueError('Backup verifier modified the protected snapshot')
                shutil.copytree(backup / 'data', trial)
                phase('validating')
                self.hook('start_candidate', candidate, run, trial)
                self.hook('candidate_check', candidate, run, trial)
                phase('switching')
                switched = True  # Handle a switch hook that fails after partial work.
                self.hook('switch', candidate, run, data)
                write_json(current_path, {'release': run})
                self.hook('post_check', candidate, run, data)
                self.hook('resume', candidate, run, data)
                paused = False
                phase('success')
            except Exception as error:
                journal['failure'] = type(error).__name__  # No credentials or command output in alerts.
                recovery_errors = []
                if switched:
                    try:
                        self.hook('quiesce', candidate, run, data)
                        paused = True
                    except Exception:
                        recovery_errors.append('quiesce')
                try:
                    self.hook('stop_candidate', candidate, run, trial)
                except Exception:
                    recovery_errors.append('stop_candidate')
                if switched:
                    try:
                        write_json(current_path, previous)
                        self.hook('rollback', old, run, data)
                    except Exception:
                        recovery_errors.append('rollback')
                try:
                    self.hook('previous_check', old, run, data)
                except Exception:
                    recovery_errors.append('previous_check')
                if paused and not recovery_errors:
                    try:
                        self.hook('resume', old, run, data)
                    except Exception:
                        recovery_errors.append('resume')
                journal['recovery_errors'] = recovery_errors
                phase('recovery_required' if recovery_errors else 'rolled_back' if switched else 'rejected')
            self.notify({'run': run, 'status': journal['status'], 'project': self.config.get('project', 'pilot'),
                         'previous': previous['release'], 'candidate': run,
                         'failure': journal.get('failure'), 'recovery_errors': journal.get('recovery_errors', []),
                         'message': {'success': 'Новая версия проверена и включена.',
                             'rejected': 'Обновление не принято. Предыдущая версия продолжает работу.',
                             'rolled_back': 'Обновление не прошло проверку. Предыдущая версия восстановлена.',
                             'recovery_required': 'Автоматическое восстановление не подтверждено. Требуется вмешательство разработчика.'}[journal['status']]})
            return journal


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    commands = parser.add_subparsers(dest='command', required=True)
    deploy = commands.add_parser('deploy');deploy.add_argument('artifact')
    restore = commands.add_parser('restore-copy');restore.add_argument('run');restore.add_argument('destination')
    commands.add_parser('notifications')
    args = parser.parse_args()
    pilot = Pilot(args.root)
    if args.command == 'deploy':
        result = pilot.deploy(args.artifact);print(json.dumps(result, indent=2))
        return 0 if result['status'] == 'success' else 1
    if args.command == 'restore-copy':
        print(pilot.restore_snapshot(args.run, args.destination))
    else:
        pilot.flush_notifications()
    return 0


if __name__ == '__main__':
    sys.exit(main())
