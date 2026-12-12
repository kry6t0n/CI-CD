"""Pull a successful, explicitly requested GitHub artifact into the test controller.

Authentication is owned by gh on the host; credentials are never copied into releases.
Production remains disabled by the controller until a real VM adapter is commissioned.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

from deploykit import Pilot
from novotent_release import verify

GH_BINARY='gh'


def configure_tools(config):
    global GH_BINARY
    value=json.loads(Path(config).read_text(encoding='utf-8-sig'))
    binary=Path(value['gh'])
    if not binary.is_absolute() or not binary.is_file() or binary.name.lower() not in ('gh','gh.exe'):
        raise ValueError('Invalid installed GitHub CLI path')
    GH_BINARY=str(binary)


def gh(*arguments):
    return subprocess.check_output([GH_BINARY,*arguments],text=True,encoding='utf-8',timeout=180)


def pull(repo,workflow,branch,root):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repo):raise ValueError('Invalid repository')
    controller=Pilot(Path(root).resolve()) # Reject uncommissioned/production roots before downloads.
    rows=json.loads(gh('run','list','--repo',repo,'--workflow',workflow,'--branch',branch,
                      '--event','workflow_dispatch','--status','success','--limit','1','--json','databaseId,headSha'))
    if not rows:return {'status':'no-approved-release'}
    run=rows[0]
    if not isinstance(run['databaseId'],int) or not re.fullmatch('[0-9a-f]{40}',run['headSha']):raise ValueError('Invalid run metadata')
    candidate=controller.root/'incoming'/('github-'+str(run['databaseId']))
    if candidate.exists():raise ValueError('Run already staged; inspect journal before retrying')
    with tempfile.TemporaryDirectory(prefix='novotent-artifact-') as folder:
        gh('run','download',str(run['databaseId']),'--repo',repo,'--name','novotent-'+run['headSha'],'--dir',folder)
        archives=list(Path(folder).glob('*.zip'))
        if len(archives)!=1:raise ValueError('Expected one application archive')
        archive=archives[0]; manifest=verify(archive)
        if manifest['commit']!=run['headSha']:raise ValueError('Artifact commit differs from GitHub run')
        candidate.mkdir()
        with zipfile.ZipFile(archive) as z:
            for name in manifest['files']:
                target=candidate/'application'/name;target.parent.mkdir(parents=True,exist_ok=True)
                target.write_bytes(z.read(name))
        verify(archive,candidate/'application')
        (candidate/'release-manifest.json').write_text(json.dumps(manifest))
    return controller.deploy(candidate)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--repo',required=True)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--workflow',default='release.yml')
    parser.add_argument('--branch',default='master')
    parser.add_argument('--tools-config',type=Path)
    args=parser.parse_args()
    if args.tools_config:configure_tools(args.tools_config)
    result=pull(args.repo,args.workflow,args.branch,args.root)
    print(json.dumps(result))
    if result['status'] not in ('success','no-approved-release'):raise SystemExit(1)
