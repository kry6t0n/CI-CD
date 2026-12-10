"""PostgreSQL backup adapter ONLY for the disposable deploykit test container."""
import json
import os
from pathlib import Path
import subprocess
import sys


def docker(*args, **kwargs):
    return subprocess.run(['docker', *args], check=True, timeout=40, **kwargs)


def check_container(container):
    if not container.startswith('deploykit-pg-test-') or not container.removeprefix('deploykit-pg-test-').isalnum():
        raise ValueError('Only disposable test containers are accepted')
    result = docker('inspect', container, stdout=subprocess.PIPE)
    info = json.loads(result.stdout)[0]
    if info['HostConfig']['NetworkMode'] != 'none' or info['Config']['Labels'].get('deploykit.test') != 'true':
        raise ValueError('Not an isolated deploykit test container')


def operation(action):
    root = Path(os.environ['DEPLOY_ROOT'])
    config = json.loads((root / 'project.json').read_text(encoding='utf-8'))
    container = config['database_container']
    check_container(container)
    dump = Path(os.environ['DEPLOY_DATA']) / 'postgres.dump'
    if action == 'export':
        with dump.open('wb') as stream:
            docker('exec', container, 'pg_dump', '-U', 'pilot', '-d', 'pilot', '-Fc', stdout=stream)
    elif action == 'verify':
        # Restore into a different database, never replace pilot.
        docker('exec', container, 'dropdb', '-U', 'pilot', '--if-exists', 'verify_backup', stdout=subprocess.DEVNULL)
        docker('exec', container, 'createdb', '-U', 'pilot', 'verify_backup')
        with dump.open('rb') as stream:
            docker('exec', '-i', container, 'pg_restore', '-U', 'pilot', '-d', 'verify_backup', '--exit-on-error', stdin=stream)
        result = docker('exec', container, 'psql', '-U', 'pilot', '-d', 'verify_backup', '-Atc', 'SELECT note FROM orders ORDER BY id', stdout=subprocess.PIPE)
        if result.stdout.strip() != b'synthetic order':
            raise ValueError('Restored database did not pass the content check')
    else:
        raise ValueError('Unknown test operation')


if __name__ == '__main__':
    operation(sys.argv[1])
