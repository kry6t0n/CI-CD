"""Read-only deployment storage inventory. Never reads environment values or removes files."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sys
import time


def reparse(path):
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def size(path):
    result = {'bytes': 0, 'files': 0, 'skippedLinks': 0, 'unreadable': 0}
    try:
        if reparse(path):
            result['skippedLinks'] += 1
        elif path.is_file():
            result.update(bytes=path.stat().st_size, files=1)
        else:
            def failed(_): result['unreadable'] += 1
            for parent, directories, files in os.walk(path, followlinks=False, onerror=failed):
                for name in list(directories):
                    try:
                        if reparse(Path(parent) / name):
                            directories.remove(name)
                            result['skippedLinks'] += 1
                    except OSError:
                        directories.remove(name)
                        result['unreadable'] += 1
                for name in files:
                    try:
                        item = Path(parent) / name
                        if reparse(item):
                            result['skippedLinks'] += 1
                        else:
                            result['bytes'] += item.stat().st_size
                            result['files'] += 1
                    except OSError:
                        result['unreadable'] += 1
    except OSError:
        result['unreadable'] += 1
    return result


def children(path, category):
    if not path.is_dir() or reparse(path):
        return []
    return [{'path': str(item), 'category': category, **size(item)} for item in path.iterdir()]


def backup_plan(root, retention, entries, free):
    protected = retention.protected(root)
    groups = {'state': [], 'database': []}
    unverified = []
    for path in root.iterdir():
        category = retention.kind(path)
        if category and path.is_dir():
            if reparse(path) or not retention.verified(path, category):
                unverified.append(path.name)
            else:
                groups[category].append(path)
    sizes = {row['path']: row['bytes'] for row in entries}
    candidates = []
    for category, paths in groups.items():
        for path in sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)[3:]:
            if path.name not in protected and (time.time()-path.stat().st_mtime >= 7*86400 or free < 3*1024**3):
                candidates.append({'name': path.name, 'category': category, 'bytes': sizes.get(str(path), 0)})
    busy = any((root/'operations'/name).exists() for name in ('constructor-running.json','constructor-pending.json','maintenance.json'))
    return {'status': 'deployment-busy' if busy else 'read-only-estimate',
            'minimumKeptPerKind': 3, 'verifiedCounts': {k: len(v) for k,v in groups.items()},
            'candidates': candidates, 'unverifiedPreserved': unverified,
            'estimatedBytes': sum(row['bytes'] for row in candidates)}


def audit(root, profile, retention=None):
    root = Path(root).absolute()
    profile = Path(profile).absolute()
    if root.resolve() != root or reparse(root):
        raise ValueError('Expected regular deployment root')
    ops = root / 'operations'
    if not (root / 'active-production.json').is_file() or not (ops / 'config.json').is_file():
        raise ValueError('Expected configured deployment')
    active = json.loads((root / 'active-production.json').read_text(encoding='utf-8-sig'))
    config = json.loads((ops / 'config.json').read_text(encoding='utf-8-sig'))
    usage = shutil.disk_usage(root)
    entries = children(root, 'deployment')
    for label, name in [('desktop', 'Desktop'), ('downloads', 'Downloads')]:
        entries.extend(children(profile / name, label))
    for path in (profile / 'AppData/Local/pip/Cache', profile / 'AppData/Local/npm-cache',
                 profile / 'AppData/Local/Temp'):
        if path.exists():
            entries.append({'path': str(path), 'category': 'cache-review', **size(path)})
    seen = {str(root.resolve())}
    for key in ('source', 'activeRuntime'):
        value = config.get(key) if key == 'source' else active.get(key)
        if value:
            path = Path(value)
            if path.exists() and str(path.resolve()) not in seen and not path.resolve().is_relative_to(root):
                entries.extend(children(path, 'protected-runtime'))
                seen.add(str(path.resolve()))
    plan = {'status': 'not-inspected'}
    if retention is not None:
        plan = backup_plan(root, retention, entries, usage.free)
    return {'schema': 1, 'timeUtc': datetime.now(timezone.utc).isoformat(), 'readOnly': True,
            'applicationRestarted': False, 'filesDeleted': False,
            'disk': {'totalBytes': usage.total, 'freeBytes': usage.free, 'usedBytes': usage.used},
            'activeCommit': active.get('activeCommit'), 'activeRuntime': active.get('activeRuntime'),
            'dependencySource': config.get('source'), 'retentionPlan': plan,
            'largestEntries': sorted(entries, key=lambda row: row['bytes'], reverse=True),
            'notes': ['Sizes are logical bytes; overlapping entries must not be added together.',
                      'Links and junction targets are excluded.',
                      'Cache and desktop entries are inventory only, not deletion approval.']}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path('C:/NovotentDeploy'))
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    profile = Path(os.environ['USERPROFILE'])
    sys.path.insert(0, str(args.root / 'operations'))
    import operations_retention
    report = audit(args.root, profile, operations_retention)
    output = args.output or profile / 'Desktop/vm-storage-report.json'
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print('READ_ONLY_STORAGE_AUDIT_SAVED ' + str(output))
    print('FREE_GIB=' + str(round(report['disk']['freeBytes'] / 1024**3, 2)))
    for item in report['largestEntries'][:12]:
        print(str(round(item['bytes'] / 1024**3, 2)) + ' GiB ' + item['path'])


if __name__ == '__main__':
    main()
