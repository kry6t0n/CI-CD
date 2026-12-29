"""Build a versioned application artifact; never reads environment or live databases."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import zipfile


def build_frontend(repo, install=True, log=None, revision=None):
    repo=Path(repo).resolve()
    # A release must never embed workstation REACT_APP_* variables or dotenv files.
    if any(p.name.startswith('.env') and p.name != '.env.example' for p in repo.iterdir()):
        raise ValueError('Build in a clean checkout without environment files')
    commit=revision or subprocess.check_output(['git','rev-parse','HEAD'],cwd=repo,text=True,stderr=subprocess.STDOUT,timeout=60).strip()
    if not re.fullmatch('[a-f0-9]{40}',commit):raise ValueError('Expected immutable application revision')
    env={k:v for k,v in os.environ.items() if k.upper() in
         ('PATH','SYSTEMROOT','WINDIR','TEMP','TMP','APPDATA','LOCALAPPDATA','USERPROFILE','HOME')}
    env.update(CI='false',GENERATE_SOURCEMAP='false',
               REACT_APP_API_PRIMARY_URL='/__backend',REACT_APP_API_BACKUP_URL='/__backend',
               REACT_APP_SQL_PRIMARY_URL='/__backend',REACT_APP_SQL_BACKUP_URL='/__backend',
               REACT_APP_LOCAL_COLLABORATION='1',REACT_APP_DATA_ENV='production')
    npm='npm.cmd' if os.name=='nt' else 'npm'
    if install: subprocess.run([npm,'ci'],cwd=repo,env=env,check=True)
    subprocess.run([npm,'run','build'],cwd=repo,env=env,check=True,
                   stdout=log,stderr=subprocess.STDOUT if log is not None else None,timeout=900)
    (repo/'build/release.json').write_text(json.dumps({'commit':commit,'apiPrefix':'/__backend'}))


def build(repo, output):
    repo = Path(repo).resolve()
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip()
    changed = subprocess.check_output(['git', 'diff', '--name-only', 'HEAD'], cwd=repo, text=True).splitlines()
    if any(not Path(name).name.startswith('.env') for name in changed):
        raise ValueError('Tracked source changes must be committed before packaging')
    if not (repo / 'build/index.html').is_file():
        raise ValueError('Run the checked production frontend build first')
    build_info=json.loads((repo/'build/release.json').read_text(encoding='utf-8'))
    if build_info.get('commit') != commit or build_info.get('apiPrefix') != '/__backend':
        raise ValueError('Frontend was not built for this commit and gateway')
    tracked = subprocess.check_output(['git', 'ls-files', '-z'], cwd=repo).decode().split('\0')
    files = {}
    for name in tracked:
        if not name or not name.startswith(('backend/', 'scripts/', 'public/')):
            continue
        path = Path(name)
        if any(p in ('__pycache__','logs','backups','temp','temp_kp','data','tests') for p in path.parts):
            continue
        if path.name.startswith('.env') or path.suffix in ('.log','.pyc','.sqlite3','.db','.dump','.env'):
            continue
        files[name] = (repo / name).read_bytes()
    for name in ('package.json','package-lock.json','START-VM-PROD-DATA.cmd'):
        files[name] = (repo / name).read_bytes()
    for path in (repo / 'build').rglob('*'):
        if path.is_symlink():
            raise ValueError('Build links forbidden')
        if path.is_file():
            files[path.relative_to(repo).as_posix()] = path.read_bytes()
    manifest = {'schema':1,'project':'novotent','commit':commit,'frontend':'production-build',
                'files':{n:hashlib.sha256(b).hexdigest() for n,b in sorted(files.items())}}
    output = Path(output); output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()): archive.writestr(name,data)
        archive.writestr('release-manifest.json',json.dumps(manifest,indent=2))
    output.with_suffix('.zip.sha256').write_text(hashlib.sha256(output.read_bytes()).hexdigest()+'\n')
    return manifest


def verify(archive_path, installed=None):
    with zipfile.ZipFile(archive_path) as archive:
        manifest=json.loads(archive.read('release-manifest.json'))
        if manifest.get('schema') != 1 or manifest.get('project') != 'novotent' or not re.fullmatch('[0-9a-f]{40}',manifest.get('commit','')):
            raise ValueError('Invalid release identity')
        if sum(entry.file_size for entry in archive.infolist()) > 512*1024*1024:
            raise ValueError('Release is too large')
        expected=set(manifest['files']) | {'release-manifest.json'}
        if len(archive.namelist()) != len(expected) or set(archive.namelist()) != expected:
            raise ValueError('Unexpected or duplicate archive entries')
        if len({name.casefold() for name in expected}) != len(expected):
            raise ValueError('Ambiguous Windows filenames')
        for name,digest in manifest['files'].items():
            path=Path(name)
            if path.is_absolute() or '..' in path.parts or '\\' in name or ':' in name or any(part.endswith((' ','.')) or part.split('.')[0].upper() in ('CON','NUL','AUX','PRN',*[f'COM{i}' for i in range(1,10)],*[f'LPT{i}' for i in range(1,10)]) for part in path.parts):
                raise ValueError('Unsafe archive entry')
            if hashlib.sha256(archive.read(name)).hexdigest() != digest:
                raise ValueError('Archive checksum mismatch: '+name)
            if installed:
                target=Path(installed)/name
                if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                    raise ValueError('Installed checksum mismatch: '+name)
    return manifest


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--repo')
    parser.add_argument('--output')
    parser.add_argument('--verify')
    parser.add_argument('--installed')
    parser.add_argument('--build',action='store_true')
    args=parser.parse_args()
    if args.verify:
        result=verify(args.verify,args.installed)
    elif args.repo and args.output:
        if args.build: build_frontend(args.repo)
        result=build(args.repo,args.output)
        verify(args.output)
    else:
        parser.error('Use --repo/--output or --verify [--installed]')
    print(json.dumps({'commit':result['commit'],'files':len(result['files'])}))
