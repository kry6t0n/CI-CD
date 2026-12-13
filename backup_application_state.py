"""Online per-store backup and private restore rehearsal; never starts an app."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
from uuid import uuid4

from verify_database_backup import command,environment,NativeCommandError


def real(path):
    path=Path(path).absolute()
    if path.resolve()!=path or path.is_symlink() or getattr(path.lstat(),'st_file_attributes',0)&0x400:
        raise ValueError('Links are forbidden in state backups')
    return path


def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for part in iter(lambda:stream.read(1024*1024),b''):h.update(part)
    return h.hexdigest()


def private_directory(path):
    path.mkdir()
    if os.name=='nt':
        import re
        env=environment();owner=command('whoami.exe',['/user','/fo','csv','/nh'],env)
        sid=re.search(rb'S-1-\d+(?:-\d+)+',owner)
        if not sid:raise ValueError('Windows owner SID unavailable')
        command('icacls.exe',[path,'/inheritance:r','/grant:r','*'+sid.group().decode()+':(OI)(CI)F','*S-1-5-18:(OI)(CI)F'],env)
    else:path.chmod(0o700)


def inventory(folder,exclude=(),application=True):
    if not folder.exists():return {}
    real(folder);found={}
    for parent,dirs,files in os.walk(folder,followlinks=False):
        for name in dirs[:]:
            path=Path(parent)/name
            if name in exclude:dirs.remove(name)
            else:real(path)
        for name in files:
            path=real(Path(parent)/name)
            if application and (name.startswith('.env') or path.suffix in ('.log','.pyc','.sqlite','.sqlite3','.db') or name.endswith(('-wal','-shm'))):continue
            stat=path.stat();found[path.relative_to(folder).as_posix()]=(stat.st_size,stat.st_mtime_ns)
    return found


def stable_copy(source,target):
    before=source.stat();target.parent.mkdir(parents=True,exist_ok=True)
    shutil.copyfile(real(source),target)
    after=source.stat()
    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns) or digest(source)!=digest(target):
        raise ValueError('Source file changed during online backup')


def sqlite_copy(source,target):
    real(source);target.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True,timeout=15)) as src:
        with closing(sqlite3.connect(target)) as dst:src.backup(dst,pages=128,sleep=.05)
    with closing(sqlite3.connect(target.as_uri()+'?mode=ro',uri=True)) as db:
        if db.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise ValueError('SQLite snapshot is corrupt')


def backup(project,root,progress=lambda phase:None):
    from dotenv import dotenv_values
    project=real(project);root=real(root)
    if not project.is_dir() or not root.is_dir() or root.is_relative_to(project):raise ValueError('Use a separate existing backup root')
    progress('state-inventory')
    if not (project/'backend/app.py').is_file() or not (project/'package.json').is_file():raise ValueError('Unexpected application directory')
    if not all((project/name).is_file() for name in ('.env','.env_global')):raise ValueError('Expected both VM environment files')
    common=('.git','.venv','node_modules','__pycache__')
    excludes={name:common+(('temp','temp_kp','logs','backups','data','storage','tzv5_files') if name=='backend' else ())
              for name in ('backend','src','public','scripts','deploy','build')}
    trees={name:inventory(project/name,excluded) for name,excluded in excludes.items()}
    attachments=inventory(project/'tzv5_files',application=False)
    configs=[p for p in project.glob('.env*') if p.is_file()]
    secret=project/'.calc-audit/windows-session-secret'
    if secret.exists():configs.append(secret)
    chat_paths={project/'.calc-audit/dev-chats.sqlite3',project/'backend/local-chat.sqlite3'}
    for config in configs:
        if config.name.startswith('.env'):
            value=dotenv_values(config,encoding='utf-8-sig').get('HANGAR_CHAT_DB')
            if value:
                path=Path(value)
                chat_paths.add(path if path.is_absolute() else project/'backend'/path)
    chat_paths=sorted({real(p) for p in chat_paths if p.exists()})
    if any(not p.is_relative_to(project) for p in chat_paths):raise ValueError('External chat storage requires an explicit backup mapping')
    total=sum(size for tree in [*trees.values(),attachments] for size,_ in tree.values())
    total+=sum(p.stat().st_size for p in [*configs,*chat_paths])
    if shutil.disk_usage(root).free<max(1024**3,total*3):raise ValueError('Insufficient state backup workspace')
    work=root/('application-backup-'+uuid4().hex);private_directory(work)
    payload=work/'snapshot';payload.mkdir()
    progress('application-files')
    for name,tree in trees.items():
        for relative in tree:stable_copy(project/name/relative,payload/'application'/name/relative)
        if inventory(project/name,excludes[name])!=tree:raise ValueError('Application tree changed during backup')
    for name in ('package.json','package-lock.json','START-VM-PROD-DATA.cmd','requirements.txt','jsconfig.json',
                 'tsconfig.json','.babelrc','.babelrc.json','.babelrc.js','babel.config.js','config-overrides.js',
                 '.eslintrc','.eslintrc.json','.eslintrc.js','.browserslistrc'):
        if (project/name).is_file():stable_copy(project/name,payload/'application'/name)
    progress('private-configuration')
    for source in configs:stable_copy(source,payload/'settings'/source.relative_to(project))
    progress('tz-attachments')
    for relative in attachments:stable_copy(project/'tzv5_files'/relative,payload/'attachments'/relative)
    if inventory(project/'tzv5_files',application=False)!=attachments:raise ValueError('Attachments changed during backup')
    progress('sqlite-online-snapshot')
    for source in chat_paths:sqlite_copy(source,payload/'chats'/source.relative_to(project))
    files={p.relative_to(payload).as_posix():digest(p) for p in payload.rglob('*') if p.is_file()}
    (work/'private-manifest.json').write_text(json.dumps({'schema':1,'sourceBackupSchema':2,'files':files},indent=2),encoding='utf-8')
    progress('restore-into-new-private-folder')
    restored=work/'restore-rehearsal';restored.mkdir()
    for name,expected in files.items():
        target=restored/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(payload/name,target)
        if digest(target)!=expected:raise ValueError('Restored file hash differs')
    for source in chat_paths:
        target=restored/'chats'/source.relative_to(project)
        with closing(sqlite3.connect(target.as_uri()+'?mode=ro',uri=True)) as db:
            if db.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise ValueError('Restored chat integrity failed')
    return {'status':'application-state-backed-up-and-restored','productionEnabled':False,'databaseModified':False,
            'sourceBackupSchema':2,
            'sourceFilesModified':False,'fileCount':len(files),'chatDatabasesVerified':len(chat_paths),
            'settingsFilesVerified':len(configs),'attachmentFilesVerified':len(attachments),
            'persistedSessionKeyIncluded':secret.exists(),'chatStoreAbsent':not bool(chat_paths),
            'backupDirectory':str(work),'coordinatedWithPostgresSnapshot':False,
            'dependencyCachesIncluded':False,'productionCutoverEnabled':False}


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',type=Path,required=True);args=parser.parse_args()
    report={'status':'state-backup-failed','productionEnabled':False,'databaseModified':False,'phase':'kit-integrity'}
    try:
        base=args.config.parent.resolve();manifest=json.loads((base/'state-kit-manifest.json').read_text(encoding='utf-8'))
        for name,expected in manifest['files'].items():
            if Path(name).name!=name or digest(base/name)!=expected:raise ValueError('State kit integrity failed')
        cfg=json.loads(args.config.read_text(encoding='utf-8'))
        def progress(phase):report.update(phase=phase);print('Checking: '+phase,flush=True)
        report.update(backup(**cfg,progress=progress),phase='completed')
    except NativeCommandError as error:
        report.update(errorType=type(error).__name__,tool=error.tool,exitCode=error.code,reason=error.reason)
    except Exception as error:report['errorType']=type(error).__name__
    (args.config.parent/'state-backup-report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(report['status']+'. Send state-backup-report.json only. Do not send snapshots or settings.')
    if report['status']!='application-state-backed-up-and-restored':raise SystemExit(1)


if __name__=='__main__':main()
