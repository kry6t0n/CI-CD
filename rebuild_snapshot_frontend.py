"""Build copied snapshot sources using a separate copy of matching dependencies."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from backup_application_state import real,digest
from verify_database_backup import environment


def dependency_inventory(folder):
    if os.name=='nt' and not str(folder).startswith('\\\\?\\'):
        folder=Path('\\\\?\\'+str(folder))
    found={};pending=[folder]
    while pending:
        parent=pending.pop()
        with os.scandir(parent) as entries:
            for entry in entries:
                if entry.name in ('.cache','.git','__pycache__'):continue
                stat=entry.stat(follow_symlinks=False)
                if entry.is_symlink() or getattr(stat,'st_file_attributes',0)&0x400:raise ValueError('Linked dependency cache requires separate preparation')
                if entry.is_dir(follow_symlinks=False):pending.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):found[Path(entry.path).relative_to(folder).as_posix()]=(stat.st_size,stat.st_mtime_ns)
    return found


def rebuild(runtime,source,work,kit,progress):
    runtime=real(runtime);source=real(source);work=real(work)
    if not runtime.is_relative_to(work) or not (work/'.vm-rehearsal-only').is_file():raise ValueError('Unmarked build directory')
    if any(runtime.glob('.env*')):raise ValueError('Dotenv forbidden in snapshot build')
    source_lock=json.loads((source/'package-lock.json').read_text(encoding='utf-8-sig'))
    snapshot_lock=json.loads((runtime/'package-lock.json').read_text(encoding='utf-8-sig'))
    if source_lock!=snapshot_lock:
        raise ValueError('Installed dependency lock does not match snapshot; working installation was not changed')
    deps=real(source/'node_modules')
    if not (deps/'react-scripts/scripts/build.js').is_file():raise ValueError('Installed CRA dependency cache is missing')
    expected=snapshot_lock['packages']['node_modules/react-scripts']['version']
    actual=json.loads((deps/'react-scripts/package.json').read_text(encoding='utf-8'))['version']
    if actual!=expected:raise ValueError('Installed CRA version does not match snapshot lock')
    progress('previous-frontend-copy-dependencies')
    inventory=dependency_inventory(deps)
    if shutil.disk_usage(work).free<sum(size for size,_ in inventory.values())+1024**3:
        raise ValueError('Insufficient space for separate dependency copy')
    target=runtime/'node_modules'
    if target.exists():raise ValueError('Snapshot dependency target must be new')
    if os.name=='nt':
        # No /MIR or move flags: only create a separate dependency copy.
        with (work/'dependency-copy.log').open('wb') as log:
            copied=subprocess.run(['robocopy.exe',str(deps),str(target),'/E','/MT:16','/R:1','/W:1','/XJ','/SL',
                                   '/XD','.cache','.git','__pycache__','/NFL','/NDL','/NJH','/NJS','/NP'],
                                  stdout=log,stderr=log,timeout=900,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if copied.returncode>=8:raise ValueError('Separate dependency copy failed; see private copy log')
    else:
        shutil.copytree(deps,target,symlinks=True,ignore=lambda parent,names:[n for n in names if n in ('.cache','.git','__pycache__')])
    if dependency_inventory(deps)!=inventory:raise ValueError('Installed dependencies changed while copying')
    copied=dependency_inventory(target)
    if {n:size for n,(size,_) in copied.items()}!={n:size for n,(size,_) in inventory.items()}:
        raise ValueError('Dependency copy is incomplete')
    build=runtime/'build'
    if build.exists():
        checked=real(build)
        if checked.parent!=runtime or not checked.is_relative_to(work):raise ValueError('Unsafe copied build path')
        shutil.rmtree(checked)
    inputs={}
    for folder in ('src','public'):
        for path in (runtime/folder).rglob('*'):
            if path.is_file():inputs[path.relative_to(runtime).as_posix()]=digest(real(path))
    for name in ('package.json','package-lock.json'):inputs[name]=digest(runtime/name)
    identity=hashlib.sha1(json.dumps(inputs,sort_keys=True).encode()).hexdigest()
    guard=work/'build-network-guard.cjs';shutil.copyfile(kit/'build_network_guard.cjs',guard)
    env=environment()
    env.update(CI='false',GENERATE_SOURCEMAP='false',BROWSERSLIST_IGNORE_OLD_DATA='true',
               REACT_APP_API_PRIMARY_URL='/__backend',REACT_APP_API_BACKUP_URL='/__backend',
               REACT_APP_SQL_PRIMARY_URL='/__backend',REACT_APP_SQL_BACKUP_URL='/__backend',
               REACT_APP_LOCAL_COLLABORATION='1',REACT_APP_DATA_ENV='production',
               NODE_OPTIONS='--require "'+guard.as_posix()+'"')
    progress('previous-frontend-build-offline')
    with (work/'previous-frontend-build.log').open('wb') as log:
        process=subprocess.Popen([shutil.which('node'),str(target/'react-scripts/scripts/build.js')],cwd=runtime,env=env,
                                 stdout=log,stderr=log,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:code=process.wait(timeout=900)
        except subprocess.TimeoutExpired:
            if os.name=='nt':subprocess.run(['taskkill.exe','/PID',str(process.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
            else:process.kill()
            process.wait(timeout=30)
            raise
    if code or not (build/'index.html').is_file():raise ValueError('Snapshot frontend build failed; see private build log')
    for name,expected in inputs.items():
        if digest(runtime/name)!=expected:raise ValueError('Snapshot sources changed during build')
    (build/'release.json').write_text(json.dumps({'commit':identity,'apiPrefix':'/__backend','identityKind':'snapshot-source-hash'}),encoding='utf-8')
    return identity
