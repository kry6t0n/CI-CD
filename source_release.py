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


def cleanup_build_cache(root, dry_run=False, now=None):
    """Called only by the serialized source builder, before any cache is in use.

    Never visits incoming artifacts, runtimes, backups, user temp or dependencies.
    Reparse points anywhere in a candidate cause that candidate to be preserved.
    """
    from operations_retention import regular_tree
    from production_watchdog import save
    root=Path(root).resolve()
    now=time.time() if now is None else now
    removed=[];skipped=[];freed=0
    cache=root/'build-cache'
    def plain(path):
        return path.exists() and path.resolve()==path.absolute() and not path.is_symlink() and not (getattr(path.lstat(),'st_file_attributes',0)&0x400)
    if not plain(cache):
        return {'status':'cache-cleanup-skipped','reason':'Cache missing or linked','removed':[]}
    # References can come from pending/active operations as well as previous receipts.
    references=[]
    for path in [root/'active-production.json',*(root/'operations').glob('*.json')]:
        if not path.exists():continue
        try:
            def visit(value):
                if isinstance(value,dict):
                    for v in value.values():visit(v)
                elif isinstance(value,list):
                    for v in value:visit(v)
                elif isinstance(value,str):
                    p=Path(value)
                    if p.is_absolute():references.append(p.resolve())
            visit(json.loads(path.read_text(encoding='utf-8-sig')))
        except (OSError,ValueError,TypeError):
            # Unreadable state: fail closed rather than miss a live reference.
            return {'status':'cache-cleanup-skipped','reason':'Unreadable operations state','removed':[]}
    def protected(path):
        return any(ref==path or ref.is_relative_to(path) or path.is_relative_to(ref) for ref in references)
    candidates=[]
    frontend=cache/'frontend'
    if plain(frontend):
        entries=sorted([p for p in frontend.iterdir() if re.fullmatch('[a-f0-9]{64}',p.name) and plain(p)],key=lambda p:p.stat().st_mtime,reverse=True)
        for path in entries[2:]:
            if now-path.stat().st_mtime>7*86400:candidates.append(path)
    compiler=cache/'compiler'
    if plain(compiler):
        for identity in compiler.iterdir():
            if not re.fullmatch('[a-f0-9]{64}',identity.name) or not plain(identity):continue
            # Only disposable compiler output; keep workspace, source receipt and junction.
            workspace=identity/'workspace'
            if not plain(workspace):continue
            path=workspace/'build'
            if plain(path) and now-path.stat().st_mtime>14*86400:candidates.append(path)
    for path in sorted(candidates,key=lambda p:p.stat().st_mtime):
        if not path.resolve().is_relative_to(cache) or protected(path) or not path.is_dir() or not regular_tree(path):
            skipped.append(str(path.relative_to(root)));continue
        size=sum(p.stat().st_size for p in path.rglob('*') if p.is_file())
        if not dry_run:shutil.rmtree(path)
        removed.append(str(path.relative_to(root)));freed+=size
    report={'status':'cache-cleanup-planned' if dry_run else 'cache-cleanup-complete',
        'removed':removed,'preserved':skipped,'bytesFreed':0 if dry_run else freed,
        'wouldFreeBytes':freed,'freeGiB':round(shutil.disk_usage(root).free/1024**3,2),
        'policy':'Only old build-cache/frontend (keep newest 2, age 7 days) and compiler workspace/build (14 days). No dependencies, backups, rollback versions or application data.'}
    if not dry_run:save(root/'operations/source-cache-cleanup.json',report)
    return report


def build_progress(root,commit,phase):
    from production_watchdog import save
    path=root/'operations/source-build-progress.json'
    previous=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    now=time.time()
    history=previous.get('history',[]) if previous.get('commit')==commit else []
    if history:history[-1]['seconds']=round(now-history[-1]['started'],2)
    history.append({'phase':phase,'started':now})
    save(path,{'commit':commit,'phase':phase,'updatedAt':now,'history':history[-30:]})


def compiler_workspace(checkout,root,tracked,runtime):
    """Keep compiler paths stable; never build within the live application."""
    node_modules=(checkout/'node_modules').resolve()
    expected=(root/'build-cache/node').resolve()
    if not node_modules.is_relative_to(expected) or not node_modules.is_dir():
        raise ValueError('Expected isolated dependency cache for compiler')
    identity=hashlib.sha256()
    for path in (checkout/'package.json',checkout/'package-lock.json',Path(__file__).with_name('novotent_release.py'),Path(__file__)):
        identity.update(path.read_bytes())
    identity.update(str(node_modules).encode())
    workspace=root/'build-cache/compiler'/identity.hexdigest()/'workspace'
    workspace.mkdir(parents=True,exist_ok=True);real_directory(workspace)
    receipt=workspace.parent/'source-files.json'
    previous=json.loads(receipt.read_text(encoding='utf-8')) if receipt.exists() else {}
    if not isinstance(previous,dict):raise ValueError('Invalid compiler source receipt')
    files={name:hashlib.sha256((checkout/name).read_bytes()).hexdigest() for name in tracked
           if name and not name.startswith(('backend/','docs/','.git')) and not Path(name).name.startswith('.env')}
    for parent,dirs,names in os.walk(workspace,followlinks=False):
        base=Path(parent)
        if base==workspace:
            for name in ('node_modules','build'):
                if name in dirs:dirs.remove(name)
            output=workspace/'build'
            if output.is_symlink() or output.resolve()!=output.absolute():raise ValueError('Unexpected compiler output link')
        for name in dirs+names:
            path=base/name
            if path.is_symlink() or path.resolve()!=path.absolute():raise ValueError('Unexpected compiler source link')
        for name in names:
            if (base/name).relative_to(workspace).as_posix() not in set(previous)|set(files):
                raise ValueError('Unexpected compiler source file')
    for name in set(previous)|set(files):
        relative=Path(name)
        if relative.is_absolute() or '..' in relative.parts or ':' in name or name.startswith(('node_modules/','build/')):
            raise ValueError('Unsafe compiler source path')
        target=workspace/relative
        if target.is_symlink() or target.resolve()!=target.absolute():raise ValueError('Unexpected compiler source link')
        if name not in files:
            if target.is_file():target.unlink()
        elif not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest()!=files[name]:
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(checkout/name,target)
    link=workspace/'node_modules'
    if os.path.lexists(link):
        if link.resolve()!=node_modules:raise ValueError('Compiler dependency link changed')
    elif os.name=='nt':subprocess.run(['cmd.exe','/c','mklink','/J',str(link),str(node_modules)],capture_output=True,check=True,timeout=20)
    else:link.symlink_to(node_modules,target_is_directory=True)
    from production_watchdog import save
    save(receipt,files)
    return workspace


def cached_frontend(checkout,root,commit,tracked,runtime=None):
    # Include every tracked build input, even unfamiliar root config files.
    inputs={name:hashlib.sha256((checkout/name).read_bytes()).hexdigest() for name in tracked
        if name and not name.startswith(('backend/','docs/','.git')) and
        not Path(name).name.startswith('.env') and not name.endswith('.md')}
    inputs['builder']=hashlib.sha256(Path(__file__).with_name('novotent_release.py').read_bytes()).hexdigest()
    inputs['orchestrator']=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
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
        os.utime(cache,None)  # Last reuse, for safe age-based eviction.
        shutil.copytree(cache,checkout/'build')
        (checkout/'build/release.json').write_text(json.dumps({'commit':commit,'apiPrefix':'/__backend'}),encoding='utf-8')
        (root/'source-build-frontend.log').write_text(f'Verified frontend cache reused for commit {commit}\n',encoding='utf-8')
        print('Source delivery: reusing verified frontend for unchanged inputs',flush=True)
        return
    with (root/'source-build-frontend.log').open('wb') as log:
        started=time.time()
        if runtime:
            workspace=compiler_workspace(checkout,root,tracked,runtime)
            build_frontend(workspace,install=False,log=log,revision=commit)
            shutil.copytree(workspace/'build',checkout/'build')
        else:build_frontend(checkout,install=False,log=log)
    from production_watchdog import save
    save(root/'operations/source-compiler-metrics.json',{'commit':commit,'seconds':round(time.time()-started,2),
        'stableCompilerWorkspace':bool(runtime),'logicalProcessors':os.cpu_count(),'diskFreeGiB':round(shutil.disk_usage(root).free/1024**3,2)})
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
    cleanup_build_cache(root)
    if shutil.disk_usage(root).free < 4 * 1024**3:
        raise ValueError('Local build requires at least 4 GiB free after safe cache cleanup; backups and rollback versions preserved')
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
