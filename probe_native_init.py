"""Diagnose a portable initdb using synthetic data; never opens application DBs."""
import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
from uuid import uuid4


def safe_output(raw,paths=(),secret=''):
    text=raw.decode('utf-8',errors='replace')
    for value in [secret,getpass.getuser(),os.environ.get('USERNAME',''),*map(str,paths)]:
        if value:text=re.sub(re.escape(value),'[redacted]',text,flags=re.I)
    text=re.sub(r'[A-Za-z]:[\\/][^\r\n"\']*','[local-path]',text)
    text=re.sub(r'S-1-\d+(?:-\d+)+','[sid]',text)
    return text[-4000:]


def probe(folder):
    folder=Path(folder).resolve()
    cfg=json.loads((folder/'backup-config.json').read_text(encoding='utf-8'))
    manifest=json.loads((folder/'backup-kit-manifest.json').read_text(encoding='utf-8'))
    server=folder/'postgresql-13-test'
    for name,digest in manifest['files'].items():
        if not name.startswith('postgresql-13-test/'):continue
        path=(folder/name).resolve()
        if not path.is_relative_to(server) or hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
            raise ValueError('Test binary integrity failure')
    root=Path(cfg['root']).resolve()
    if not root.is_dir() or root.is_symlink() or getattr(root.lstat(),'st_file_attributes',0)&0x400:
        raise ValueError('Expected existing real deployment root')
    work=root/('native-init-probe-'+uuid4().hex);work.mkdir()
    env={k:v for k,v in os.environ.items() if k.upper() in
         ('PATH','SYSTEMROOT','WINDIR','TEMP','TMP','APPDATA','LOCALAPPDATA','USERPROFILE')}
    env.update(LC_ALL='C',LANG='C',PGCLIENTENCODING='UTF8')
    owner=subprocess.check_output(['whoami.exe','/user','/fo','csv','/nh'],env=env,timeout=10)
    match=re.search(rb'S-1-\d+(?:-\d+)+',owner)
    if not match:raise ValueError('Windows owner SID unavailable')
    acl=subprocess.run(['icacls.exe',str(work),'/inheritance:r','/grant:r',
                        '*'+match.group().decode()+':(OI)(CI)F','*S-1-5-18:(OI)(CI)F'],env=env,capture_output=True,timeout=15)
    if acl.returncode:raise ValueError('Synthetic workspace ACL failed')
    password=secrets.token_urlsafe(24);pwfile=work/'password.tmp';pwfile.write_text(password,encoding='ascii')
    try:
        result=subprocess.run([str(server/'bin/initdb.exe'),'-D',str(work/'data'),'-U','synthetic_probe',
                               '-A','scram-sha-256','--pwfile',str(pwfile),'--locale=C','--encoding=UTF8'],
                              env=env,capture_output=True,timeout=90)
        return {'status':'native-init-ok' if result.returncode==0 else 'native-init-failed',
                'phase':'synthetic-initdb','exitCode':result.returncode,
                'diagnostic':safe_output(result.stdout+b'\n'+result.stderr,[folder,root,work],password),
                'binaryPathContainsNonAscii':not str(server).isascii(),
                'binaryPathLength':len(str(server)),
                'productionEnabled':False,'databaseAccessed':False,'databaseModified':False,
                'serviceInstalled':False,'serverLeftRunning':False}
    finally:pwfile.unlink(missing_ok=True)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--folder',type=Path,required=True);args=parser.parse_args()
    try:report=probe(args.folder)
    except Exception as error:report={'status':'native-probe-error','errorType':type(error).__name__,
                                    'databaseAccessed':False,'databaseModified':False}
    (args.folder/'native-init-report.json').write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8')
    print(report['status']+'. Send native-init-report.json. Application databases were not accessed.')


if __name__=='__main__':main()
