"""Remove only verified obsolete copies within the deployment root."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import time


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def digest(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def regular_tree(root):
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = Path(parent) / name
            info = path.lstat()
            if path.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
                return False
    return True


def valid_state(path):
    manifest = read(path / 'private-manifest.json')
    if manifest.get('schema') != 1 or manifest.get('sourceBackupSchema') != 2:
        return False
    files = manifest.get('files')
    if not isinstance(files, dict) or not files:
        return False
    for folder in ('snapshot', 'restore-rehearsal'):
        base = path / folder
        if not base.is_dir() or not regular_tree(base):
            return False
        actual = {f.relative_to(base).as_posix() for f in base.rglob('*') if f.is_file()}
        if actual != set(files):
            return False
        for name, expected in files.items():
            if PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts or ':' in name or '\\' in name:
                return False
            if not isinstance(expected, str) or not re.fullmatch('[a-f0-9]{64}', expected) or digest(base / name) != expected:
                return False
    return True


def valid_database(path):
    result = read(path / 'verification.json')
    archive = path / 'postgres.dump'
    return (result.get('status') == 'backup-restored-and-verified'
            and result.get('sourceReadOnly') is True and result.get('restoreTarget') == 'new-loopback-cluster'
            and result.get('databaseModified') is False and archive.is_file()
            and archive.stat().st_size == result.get('dumpBytes') and digest(archive) == result.get('dumpSha256'))


def kind(path):
    if re.fullmatch('application-backup-[a-f0-9]{32}', path.name):
        return 'state'
    if re.fullmatch('backup-check-[a-f0-9]{32}', path.name):
        return 'database'
    return None


def verified(path, category):
    try:
        return regular_tree(path) and (valid_state(path) if category == 'state' else valid_database(path))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def protected(root):
    result = set()

    def visit(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key != 'text':
                    visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, str):
            candidate = Path(value)
            if candidate.is_absolute() and candidate.is_relative_to(root):
                relative = candidate.relative_to(root)
                if relative.parts:
                    result.add(relative.parts[0])

    for name in ('active-production.json', 'operations/config.json', 'operations/integrity-baseline.json',
                 'operations/frontend-before-update.json', 'operations/constructor-update-report.json',
                 'operations/constructor-checkpoint.json'):
        path = root / name
        if path.exists():
            visit(read(path))
    return result


@contextmanager
def lock(root):
    with (root / 'operations/retention.lock').open('a+b') as stream:
        if os.name == 'nt':
            import msvcrt
            stream.seek(0)
            stream.write(b'1')
            stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def cleanup(root, keep=3, age_days=7, reserve_bytes=3 * 1024**3, dry_run=False):
    root = Path(root).absolute()
    if root.resolve() != root or not (root / 'active-production.json').is_file() or keep < 3 or age_days < 0:
        raise ValueError('Expected an existing deployment with at least three retained backups')
    ops = root / 'operations'
    # A worker may still be creating or restoring the newest snapshot.
    if any((ops / name).exists() for name in ('constructor-running.json', 'constructor-pending.json', 'maintenance.json')):
        return {'status': 'retention-deferred', 'removed': [], 'bytesFreed': 0}
    with lock(root):
        protected_names = protected(root)
        groups = {'state': [], 'database': []}
        skipped = []
        for path in root.iterdir():
            category = kind(path)
            if not category or not path.is_dir():
                continue
            if path.is_symlink() or getattr(path.lstat(), 'st_file_attributes', 0) & 0x400 or not verified(path, category):
                skipped.append(path.name)
                continue
            groups[category].append(path)
        removed, total = [], 0
        free = shutil.disk_usage(root).free
        for category, entries in groups.items():
            entries.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            for path in reversed(entries[keep:]):
                if path.name in protected_names:
                    continue
                if time.time() - path.stat().st_mtime < age_days * 86400 and free >= reserve_bytes:
                    continue
                if path.parent != root or path.resolve() != path or not verified(path, category):
                    raise ValueError('Backup changed during retention')
                size = sum(f.stat().st_size for f in path.rglob('*') if f.is_file())
                if not dry_run:
                    shutil.rmtree(path)
                removed.append(path.name)
                total += size
                free += size
        return {'status': 'retention-planned' if dry_run else 'retention-complete', 'removed': removed,
                'bytesFreed': total, 'unverifiedPreserved': skipped, 'minimumKeptPerKind': keep}
