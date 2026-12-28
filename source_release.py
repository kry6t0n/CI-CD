"""Build a GitHub commit locally; no Actions API or production mutations."""
import json
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

from novotent_release import build_frontend, build, verify
from stage_novotent_release import real_directory, digest_tree, run_gh


def backend_test_python(checkout, work, runtime, env, root):
    requirements = checkout / 'backend/requirements.txt'
    for line in requirements.read_text(encoding='utf-8').splitlines():
        if line.strip() and not re.fullmatch(r'[A-Za-z0-9][\w.-]*[\d.,<>=!~]*(?:; sys_platform == .win32.)?', line):
            raise ValueError('Only named Python packages supported')
    test_python = work / 'test-venv/Scripts/python.exe'
    print('Source delivery: preparing isolated backend test dependencies', flush=True)
    dependency_commands = [
        [runtime['python'], '-m', 'venv', str(work / 'test-venv')],
        [str(test_python), '-m', 'pip', 'install', '--only-binary=:all:',
         '--disable-pip-version-check', '-r', str(requirements)],
        [str(test_python), '-m', 'pip', 'check'],
    ]
    with (root / 'source-build-backend-dependencies.log').open('wb') as log:
        for command in dependency_commands:
            subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=600)
    return test_python


def source_stage(root, config):
    print('Source delivery: reading master from GitHub', flush=True)
    root = real_directory(root)
    ops = root / 'operations'
    tools = json.loads((root / 'tools.json').read_text(encoding='utf-8-sig'))
    runtime = json.loads((ops / 'config.json').read_text(encoding='utf-8-sig'))
    repo, branch = config['repository'], config['branch']
    if not re.fullmatch(r'[\w.-]+/[\w.-]+', repo) or branch != 'master':
        raise ValueError('Unexpected source repository or branch')
    commit = json.loads(run_gh(tools['gh'], ['api', f'repos/{repo}/git/ref/heads/{branch}']))['object']['sha']
    if not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError('Invalid source revision')
    run_id = int(commit[:12], 16)
    incoming = root / 'incoming'
    incoming.mkdir(exist_ok=True)
    real_directory(incoming)
    destination = incoming / f'run-{run_id}-artifact-0-{commit[:12]}'
    report = {'runId': run_id, 'artifactId': 0, 'commit': commit}
    receipt_path = ops / 'source-build-receipts.json'
    receipts = json.loads(receipt_path.read_text(encoding='utf-8')) if receipt_path.exists() else {}
    if destination.exists():
        manifest = json.loads((destination / 'release-manifest.json').read_text(encoding='utf-8'))
        manifest_hash = hashlib.sha256((destination / 'release-manifest.json').read_bytes()).hexdigest()
        if (receipts.get(commit) != manifest_hash or manifest['commit'] != commit
                or digest_tree(destination / 'application') != manifest['files']):
            raise ValueError('Local source package changed')
        return {**report, 'status': 'already-staged'}
    if shutil.disk_usage(root).free < 4 * 1024**3:
        raise ValueError('Local build requires at least 4 GiB free')
    env = {k: v for k, v in os.environ.items() if k.upper() in (
        'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'APPDATA',
        'LOCALAPPDATA', 'USERPROFILE', 'HOME', 'GH_CONFIG_DIR')}
    env['PATH'] = str(Path(runtime['node']).parent) + os.pathsep + env.get('PATH', '')
    with tempfile.TemporaryDirectory(prefix='source-build-', dir=incoming) as temporary:
        work = Path(temporary)
        print('Source delivery: cloning isolated checkout', flush=True)
        checkout = work / 'checkout'
        subprocess.run([tools['gh'], 'repo', 'clone', repo, str(checkout), '--', '-c', 'core.autocrlf=false', '--no-checkout'],
                       env=env, capture_output=True, check=True, timeout=300)
        subprocess.run(['git', '-C', str(checkout), 'checkout', '--detach', commit],
                       env=env, capture_output=True, check=True, timeout=60)
        tracked = subprocess.check_output(
            ['git', '-C', str(checkout), 'ls-files', '-z'], env=env).decode().split('\0')
        for name in tracked:
            if name and (checkout / name).is_symlink():
                raise ValueError('Source links forbidden')
        for file in checkout.glob('.env*'):
            if file.name != '.env.example':
                file.unlink()
        previous_path = os.environ.get('PATH', '')
        os.environ['PATH'] = env['PATH']
        try:
            print('Source delivery: installing isolated dependencies', flush=True)
            subprocess.run(['npm.cmd', 'ci', '--no-audit', '--no-fund',
                            '--fetch-timeout=120000', '--fetch-retries=1'],
                           cwd=checkout, env=env, capture_output=True, check=True, timeout=600)
        finally:
            os.environ['PATH'] = previous_path
        test_env = {**env, 'CI': 'true'}
        # Test candidate backend dependencies in isolation; never pip-install
        # into the running application's interpreter during source preflight.
        test_python = backend_test_python(checkout, work, runtime, env, root)
        checks = [
            (['npm.cmd', 'test', '--', '--watchAll=false', '--runInBand'], test_env),
            ([str(test_python), '-m', 'unittest', 'discover',
              '-s', 'backend/tests', '-p', 'test_*.py'], {**env, 'PYTHONIOENCODING': 'utf-8'}),
        ]
        for command, check_env in checks:
            print('Source delivery: testing ' + ('frontend' if command[0] == 'npm.cmd' else 'backend'), flush=True)
            result = subprocess.run(command, cwd=checkout, env=check_env, capture_output=True, timeout=1200 if command[0] == 'npm.cmd' else 600)
            if result.returncode:
                (root / 'source-build-failure.txt').write_bytes(result.stdout + result.stderr)
                raise ValueError('Source tests failed; see source-build-failure.txt')
        previous_path = os.environ.get('PATH', '')
        os.environ['PATH'] = env['PATH']
        try:
            print('Source delivery: building frontend', flush=True)
            with (root / 'source-build-frontend.log').open('wb') as log:
                try:
                    build_frontend(checkout, install=False, log=log)
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                    log.write(f'\n{type(error).__name__}: {error.cmd!r}\n'.encode('utf-8'))
                    output = getattr(error, 'output', None)
                    if output:
                        log.write(output.encode('utf-8') if isinstance(output, str) else output)
                    raise ValueError('Frontend build failed; see source-build-frontend.log') from error
        finally:
            os.environ['PATH'] = previous_path
        print('Source delivery: verifying and staging package', flush=True)
        artifact = work / 'release.zip'
        manifest = build(checkout, artifact)
        verify(artifact)
        packaged = work / 'verified'
        app = packaged / 'application'
        app.mkdir(parents=True)
        with zipfile.ZipFile(artifact) as package:
            for name in manifest['files']:
                target = app / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(package.read(name))
        verify(artifact, app)
        (packaged / 'release-manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        packaged.rename(destination)
        receipts[commit] = hashlib.sha256((destination / 'release-manifest.json').read_bytes()).hexdigest()
        from production_watchdog import save
        save(receipt_path, receipts)
    return {**report, 'status': 'artifact-staged'}
