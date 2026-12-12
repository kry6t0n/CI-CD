"""Package a committed, credential-free one-time Windows prerequisites kit."""
import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
import zipfile

ROOT=Path(__file__).resolve().parent
FILES=('SETUP-WINDOWS.cmd','Install-WindowsTools.ps1','PostgresArchiveResolver.ps1','HttpArchiveStream.cs',
       'windows_db_probe.py','WINDOWS-TOOLS-README.txt')


def package(gh_archive,output,postgres13_config=None):
    commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    files={name:subprocess.check_output(['git','show',commit+':'+name],cwd=ROOT) for name in FILES}
    expected=re.search(rb"\$expectedGh='([A-F0-9]{64})'",files['Install-WindowsTools.ps1']).group(1).decode().lower()
    gh_data=Path(gh_archive).read_bytes()
    if hashlib.sha256(gh_data).hexdigest()!=expected:raise ValueError('GitHub CLI digest differs from the pinned upstream release')
    files['gh_2.107.0_windows_amd64.zip']=gh_data
    if postgres13_config:
        config=json.loads(Path(postgres13_config).read_text(encoding='utf-8-sig'))
        client=next(row for row in config['postgresClients'] if row['major']==13)
        source='https://get.enterprisedb.com/postgresql/postgresql-13.23-1-windows-x64-binaries.zip'
        if client['source']!=source:raise ValueError('Expected the verified official PostgreSQL 13.23 archive source')
        payload={}
        for name,digest in client['fileSha256'].items():
            if '/' in name or '\\' in name or Path(name).name!=name:raise ValueError('Invalid client file name')
            if name.lower().endswith('.dll') or name in ('pg_dump.exe','pg_restore.exe','psql.exe'):
                member='pgsql/bin/'+name
            elif name in ('commandlinetools_3rd_party_licenses.txt','server_license.txt','server_license.html'):
                member='pgsql/'+name
            else:raise ValueError('Unexpected client payload')
            data=(Path(client['directory'])/name).read_bytes()
            if hashlib.sha256(data).hexdigest()!=digest.lower():raise ValueError('Downloaded client file was modified: '+name)
            payload[member]=data
        required={'pgsql/bin/'+name for name in ('pg_dump.exe','pg_restore.exe','psql.exe')}
        if not required.issubset(payload) or not {'pgsql/server_license.txt','pgsql/server_license.html'}.intersection(payload):
            raise ValueError('Incomplete client tools or vendor license')
        buffer=BytesIO()
        with zipfile.ZipFile(buffer,'w',zipfile.ZIP_DEFLATED) as archive:
            for name,data in sorted(payload.items()):archive.writestr(name,data)
            archive.writestr('provenance.json',json.dumps({'source':source,'version':'13.23','files':{name:hashlib.sha256(data).hexdigest() for name,data in payload.items()}},indent=2))
        files['postgresql-13.23-client-windows-x64.zip']=buffer.getvalue()
    manifest={'schema':1,'commit':commit,'files':{name:hashlib.sha256(data).hexdigest() for name,data in files.items()}}
    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
        for name,data in files.items():archive.writestr(name,data)
        archive.writestr('bootstrap-manifest.json',json.dumps(manifest,indent=2))
    with zipfile.ZipFile(output) as archive:
        if archive.testzip() is not None:raise ValueError('Corrupt setup archive')
        if set(archive.namelist()) != set(files)|{'bootstrap-manifest.json'}:raise ValueError('Unexpected setup payload')
    digest=hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix('.zip.sha256').write_text(digest+'\n',encoding='ascii')
    print(json.dumps({'commit':commit,'files':len(files)+1,'bytes':output.stat().st_size,'sha256':digest}))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--gh-archive',required=True);parser.add_argument('--output',required=True)
    parser.add_argument('--postgres13-config')
    args=parser.parse_args();package(args.gh_archive,args.output,args.postgres13_config)
