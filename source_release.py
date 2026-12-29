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
import time
from contextlib import contextmanager

from novotent_release import build_frontend, build, verify
from stage_novotent_release import real_directory, digest_tree, run_gh


@contextmanager
def source_workspace(incoming):
    with tempfile.TemporaryDirectory(prefix='source-build-',dir=incoming) as temporary:
        try:yield temporary
        finally:
            link=Path(temporary)/'checkout/node_modules'
            if os.path.lexists(link):
                expected=(incoming.parent/'build-cache/node').resolve()
                if not link.resolve().is_relative_to(expected):raise ValueError('Unexpected dependency junction target')
                if os.name=='nt':link.rmdir()
                else:link.unlink()


def build_progress(root,commit,phase):
    from production_watchdog import save
    path=root/'operations/source-build-progress.json'
    previous=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    now=time.time()
    history=previous.get('history',[]) if previous.get('commit')==commit else []
    if history:history[-1]['seconds']=round(now-history[-1]['started'],2)
    history.append({'phase':phase,'started':now})
    save(path,{'commit':commit,'phase':phase,'updatedAt':now,'history':history[-30:]})


def cached_frontend(checkout,root,commit,tracked,runtime=None):
    # Include every tracked build input, even unfamiliar root config files.
    inputs={name:hashlib.sha256((checkout/name).read_bytes()).hexdigest() for name in tracked
        if name and not name.startswith(('backend/','docs/','.git')) and
        not Path(name).name.startswith('.env') and not name.endswith('.md')}
    inputs['builder']=hashlib.sha256(Path(__file__).with_name('novotent_release.py').read_bytes()).hexdigest()
    if runtime:
        node=Path(runtime['node'])
        inputs['node']=hashlib.sha256(node.read_bytes()).hexdigest() if node.is_file() else str(node)
    key=hashlib.sha256(json.dumps(inputs,sort_keys=True).encode()).hexdigest()
    cache=root/'build-cache/frontend'/key
    receipts_path=root/'operations/source-frontend-cache.json'
    receipts=json.loads(receipts_path.read_text(encoding='utf-8')) if receipts_path.exists() else {}
    if cache.exists():
        real_directory(cache)
        expected=receipts.get(key)
        if not expected or digest_tree(cache)!=expected:raise ValueError('Verified frontend cache changed')
        shutil.copytree(cache,checkout/'build')
        (checkout/'build/release.json').write_text(json.dumps({'commit':commit,'apiPrefix':'/__backend'}),encoding='utf-8')
        (root/'source-build-frontend.log').write_text(f'Verified frontend cache reused for commit {commit}\n',encoding='utf-8')
        print('Source delivery: reusing verified frontend for unchanged inputs',flush=True)
        return
    with (root/'source-build-frontend.log').open('wb') as log:
        build_frontend(checkout,install=False,log=log)
    cache.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='frontend-cache-',dir=cache.parent) as temporary:
        staged=Path(temporary)/'build';shutil.copytree(checkout/'build',staged)
        receipts[key]=digest_tree(staged)
        staged.rename(cache)
    from production_watchdog import save
    save(receipts_path,receipts)


def dependency_cache(root, kind, files, executable):
    """Key by exact dependency declarations and interpreter binary, never live runtime."""
    identity=hashlib.sha256()
    for path in files:
        identity.update(path.name.encode());identity.update(path.read_bytes())
    binary=Path(executable)
    identity.update(str(binary).encode())
    if binary.is_file():identity.update(hashlib.sha256(binary.read_bytes()).digest())
    base=root/'build-cache'/kind/identity.hexdigest()
    base.mkdir(parents=True,exist_ok=True);real_directory(base)
    return base


def frontend_dependencies(checkout,runtime,env,root):
    cache=dependency_cache(root,'node',[checkout/'package.json',checkout/'package-lock.json'],runtime['node'])
    receipt=cache/'ready.json';modules=cache/'node_modules'
    cli=modules/'react-scripts/bin/react-scripts.js'
    if not receipt.exists() or not cli.is_file():
        receipt.unlink(missing_ok=True)
        for name in ('package.json','package-lock.json'):shutil.copyfile(checkout/name,cache/name)
        with (root/'source-build-node-dependencies.log').open('wb') as log:
            subprocess.run(['npm.cmd','ci','--no-audit','--no-fund','--prefer-offline',
                '--fetch-timeout=120000','--fetch-retries=1'],cwd=cache,env=env,
                stdout=log,stderr=subprocess.STDOUT,check=True,timeout=600)
        if not cli.is_file():raise ValueError('Incomplete frontend dependency cache')
        receipt.write_text(json.dumps({'created':time.time()}),encoding='utf-8')
    else:print('Source delivery: reusing isolated Node dependencies',flush=True)
    target=checkout/'node_modules'
    if os.name=='nt':
        subprocess.run(['cmd.exe','/c','mklink','/J',str(target),str(modules)],capture_output=True,check=True,timeout=20)
    else:target.symlink_to(modules,target_is_directory=True)


def backend_test_python(checkout, work, runtime, env, root):
    requirements = checkout / 'backend/requirements.txt'
    for line in requirements.read_text(encoding='utf-8').splitlines():
        if line.strip() and not re.fullmatch(r'[A-Za-z0-9][\w.-]*[\d.,<>=!~]*(?:; sys_platform == .win32.)?', line):
            raise ValueError('Only named Python packages supported')
    cache=dependency_cache(root,'python',[requirements],runtime['python'])
    test_python = cache / 'venv/Scripts/python.exe'
    receipt=cache/'ready.json'
    if receipt.exists() and test_python.is_file():
        subprocess.run([str(test_python),'-m','pip','check'],env=env,capture_output=True,check=True,timeout=60)
        print('Source delivery: reusing isolated Python dependencies',flush=True)
        return test_python
    receipt.unlink(missing_ok=True)
    print('Source delivery: preparing isolated backend test dependencies', flush=True)
    dependency_commands = [
        [runtime['python'], '-m', 'venv', str(cache / 'venv')],
        [str(test_python), '-m', 'pip', 'install', '--only-binary=:all:',
         '--disable-pip-version-check', '-r', str(requirements)],
        [str(test_python), '-m', 'pip', 'check'],
    ]
    with (root / 'source-build-backend-dependencies.log').open('wb') as log:
        for command in dependency_commands:
            subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=600)
    receipt.write_text(json.dumps({'created':time.time()}),encoding='utf-8')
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
    failure=root/'source-build-failure.txt'
    if failure.exists():failure.rename(root/f'source-build-failure-{time.time_ns()}.txt')
    build_progress(root,commit,'reading_source')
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
        build_progress(root,commit,'complete')
        return {**report, 'status': 'already-staged'}
    if shutil.disk_usage(root).free < 4 * 1024**3:
        raise ValueError('Local build requires at least 4 GiB free')
    env = {k: v for k, v in os.environ.items() if k.upper() in (
        'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'APPDATA',
        'LOCALAPPDATA', 'USERPROFILE', 'HOME', 'GH_CONFIG_DIR')}
    env['PATH'] = str(Path(runtime['node']).parent) + os.pathsep + env.get('PATH', '')
    with source_workspace(incoming) as temporary:
        work = Path(temporary)
        print('Source delivery: cloning isolated checkout', flush=True)
        build_progress(root,commit,'checkout')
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
            build_progress(root,commit,'node_dependencies')
            frontend_dependencies(checkout,runtime,env,root)
        finally:
            os.environ['PATH'] = previous_path
        test_env = {**env, 'CI': 'true'}
        # Test candidate backend dependencies in isolation; never pip-install
        # into the running application's interpreter during source preflight.
        build_progress(root,commit,'python_dependencies')
        test_python = backend_test_python(checkout, work, runtime, env, root)
        checks = [
            (['npm.cmd', 'test', '--', '--watchAll=false', '--runInBand'], test_env),
            ([str(test_python), '-m', 'unittest', 'discover',
              '-s', 'backend/tests', '-p', 'test_*.py'], {**env, 'PYTHONIOENCODING': 'utf-8'}),
        ]
        for command, check_env in checks:
            build_progress(root,commit,'frontend_tests' if command[0]=='npm.cmd' else 'backend_tests')
            print('Source delivery: testing ' + ('frontend' if command[0] == 'npm.cmd' else 'backend'), flush=True)
            result = subprocess.run(command, cwd=checkout, env=check_env, capture_output=True, timeout=1200 if command[0] == 'npm.cmd' else 600)
            test_name='frontend' if command[0]=='npm.cmd' else 'backend'
            (root/f'source-build-{test_name}-tests.log').write_bytes(result.stdout+result.stderr)
            if result.returncode:
                (root / 'source-build-failure.txt').write_bytes(result.stdout + result.stderr)
                raise ValueError('Source tests failed; see source-build-failure.txt')
        previous_path = os.environ.get('PATH', '')
        os.environ['PATH'] = env['PATH']
        try:
            print('Source delivery: building frontend', flush=True)
            build_progress(root,commit,'frontend_build_or_cache')
            cached_frontend(checkout,root,commit,tracked,runtime)
        finally:
            os.environ['PATH'] = previous_path
        print('Source delivery: verifying and staging package', flush=True)
        build_progress(root,commit,'packaging')
        # Remove only the checkout junction, never the shared dependency directory.
        link=checkout/'node_modules'
        if os.name=='nt':link.rmdir()
        else:link.unlink()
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
    build_progress(root,commit,'complete')
    return {**report, 'status': 'artifact-staged'}
