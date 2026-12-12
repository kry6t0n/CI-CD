"""Package a committed, credential-free one-time Windows prerequisites kit."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import zipfile

ROOT=Path(__file__).resolve().parent
FILES=('SETUP-WINDOWS.cmd','Install-WindowsTools.ps1','HttpArchiveStream.cs',
       'windows_db_probe.py','WINDOWS-TOOLS-README.txt')


def package(gh_archive,output):
    commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    files={name:subprocess.check_output(['git','show',commit+':'+name],cwd=ROOT) for name in FILES}
    expected=re.search(rb"\$expectedGh='([A-F0-9]{64})'",files['Install-WindowsTools.ps1']).group(1).decode().lower()
    gh_data=Path(gh_archive).read_bytes()
    if hashlib.sha256(gh_data).hexdigest()!=expected:raise ValueError('GitHub CLI digest differs from the pinned upstream release')
    files['gh_2.107.0_windows_amd64.zip']=gh_data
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
    args=parser.parse_args();package(args.gh_archive,args.output)
