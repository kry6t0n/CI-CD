"""Fetch and validate a CI release on Windows. Never starts apps or accesses a DB."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import quote
import zipfile

from novotent_release import verify


class GithubFailure(RuntimeError):
    def __init__(self,status=None):
        self.status=status


def run_gh(binary,args):
    allowed=('PATH','SYSTEMROOT','WINDIR','TEMP','TMP','USERPROFILE','APPDATA','LOCALAPPDATA','HOME',
             'GH_CONFIG_DIR','HTTPS_PROXY','HTTP_PROXY','ALL_PROXY','NO_PROXY','SSL_CERT_FILE','SSL_CERT_DIR')
    env={k:v for k,v in os.environ.items() if k.upper() in allowed}
    env.update(GH_HOST='github.com',GH_PROMPT_DISABLED='1',GIT_TERMINAL_PROMPT='0',NO_COLOR='1')
    result=subprocess.run([str(binary),*args],env=env,capture_output=True,text=True,encoding='utf-8',timeout=180)
    if result.returncode:
        match=re.search(r'HTTP (\d{3})',result.stderr or '')
        raise GithubFailure(int(match.group(1)) if match else None)
    return result.stdout


def real_directory(path):
    path=Path(path).absolute()
    if not path.is_dir() or path.resolve()!=path or path.is_symlink() or getattr(path.lstat(),'st_file_attributes',0)&0x400:
        raise ValueError('Expected a real deployment directory')
    return path


def digest_tree(root):
    result={}
    for path in root.rglob('*'):
        if path.is_symlink() or getattr(path.lstat(),'st_file_attributes',0)&0x400:raise ValueError('Links forbidden in staged release')
        if path.is_file():result[path.relative_to(root).as_posix()]=hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def stage(root,config,runner=run_gh,progress=lambda phase:None):
    local_config = Path(root) / 'operations/delivery-config.json'
    if local_config.exists():
        settings = json.loads(local_config.read_text(encoding='utf-8-sig'))
        if settings.get('buildProvider') == 'windows-source':
            from source_release import source_stage
            return source_stage(root, config)
    progress('local-tools')
    root=real_directory(root)
    tools=json.loads((root/'tools.json').read_text(encoding='utf-8-sig'))
    binary=Path(tools['gh'])
    if not binary.is_absolute() or not binary.is_file() or binary.name.lower() not in ('gh.exe','gh'):
        raise ValueError('Invalid configured GitHub CLI')
    repo=config['repository'];branch=config['branch'];workflow=config.get('workflow','.github/workflows/release.yml')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repo) or workflow!='.github/workflows/release.yml':
        raise ValueError('Invalid repository or workflow')
    prefix='/repos/'+repo+'/actions/'
    print('Checking GitHub build status...',flush=True)
    progress('github-build-status')
    runs=json.loads(runner(binary,['api','--hostname','github.com',prefix+'runs?branch='+quote(branch,safe='')+'&per_page=30']))
    matching=[row for row in runs.get('workflow_runs',[]) if row.get('path')==workflow and row.get('head_branch')==branch and row.get('event') in ('push','workflow_dispatch')]
    report={'schema':1,'mode':'stage-only','productionEnabled':False,'databaseAccessed':False}
    if not matching:return {**report,'status':'workflow-not-found'}
    run=max(matching,key=lambda row:int(row['id']))
    run_id=run['id'];commit=run['head_sha']
    if not isinstance(run_id,int) or not re.fullmatch('[0-9a-f]{40}',commit):raise ValueError('Invalid CI identity')
    report.update(runId=run_id,commit=commit)
    if run['status']!='completed':return {**report,'status':'build-in-progress'}
    if run.get('conclusion')!='success':
        progress('github-failed-build-steps')
        jobs=json.loads(runner(binary,['api','--hostname','github.com',prefix+'runs/'+str(run_id)+'/jobs']))
        failed=[{'jobId':job['id'],'stepNumber':step['number']} for job in jobs.get('jobs',[]) for step in job.get('steps',[]) if step.get('conclusion')=='failure']
        return {**report,'status':'build-not-successful','conclusion':run.get('conclusion'),'failedSteps':failed}
    progress('github-artifact-metadata')
    listing=json.loads(runner(binary,['api','--hostname','github.com',prefix+'runs/'+str(run_id)+'/artifacts?per_page=100']))
    artifacts=[item for item in listing.get('artifacts',[]) if item.get('name')=='novotent-'+commit]
    if len(artifacts)!=1:return {**report,'status':'artifact-not-found'}
    artifact=artifacts[0]
    if artifact.get('expired'):return {**report,'status':'artifact-expired'}
    artifact_id=artifact.get('id')
    if not isinstance(artifact_id,int) or artifact_id<=0:raise ValueError('Invalid artifact identity')
    origin={'runId':run_id,'commit':commit,'artifactId':artifact_id,'digest':artifact.get('digest')}
    report['artifactId']=artifact_id
    incoming=root/'incoming';incoming.mkdir(exist_ok=True);real_directory(incoming)
    destination=incoming/('run-'+str(run_id)+'-artifact-'+str(artifact_id)+'-'+commit[:12])
    if destination.exists():
        real_directory(destination)
        manifest=json.loads((destination/'release-manifest.json').read_text(encoding='utf-8'))
        cached=json.loads((destination/'stage-origin.json').read_text(encoding='utf-8'))
        required={'build/index.html','build/release.json','backend/app.py'}
        if cached!=origin or manifest.get('commit')!=commit or manifest.get('frontend')!='production-build' or not required.issubset(manifest.get('files',{})) or digest_tree(real_directory(destination/'application'))!=manifest['files']:
            raise ValueError('Previously staged release was modified')
        return {**report,'status':'already-staged','fileCount':len(manifest['files'])}
    size=artifact.get('size_in_bytes')
    if not isinstance(size,int) or size<=0 or size>128*1024*1024:raise ValueError('Unexpected artifact size')
    if shutil.disk_usage(root).free<max(512*1024*1024,3*size):raise ValueError('Insufficient staging space')
    print('Downloading CI artifact; the working application stays running...',flush=True)
    progress('github-artifact-download')
    with tempfile.TemporaryDirectory(prefix='.stage-',dir=incoming) as folder:
        temporary=Path(folder)
        runner(binary,['run','download',str(run_id),'--repo',repo,'--name','novotent-'+commit,'--dir',str(temporary)])
        archives=list(temporary.glob('*.zip'))
        if len(archives)!=1:raise ValueError('Expected one CI application ZIP')
        progress('artifact-integrity')
        archive=archives[0];manifest=verify(archive)
        if manifest['commit']!=commit or manifest.get('frontend')!='production-build':raise ValueError('CI artifact identity mismatch')
        if not {'build/index.html','build/release.json','backend/app.py'}.issubset(manifest['files']):raise ValueError('Incomplete release')
        packaged=temporary/'verified';application=packaged/'application';application.mkdir(parents=True)
        with zipfile.ZipFile(archive) as source:
            version=json.loads(source.read('build/release.json'))
            if version.get('commit')!=commit or version.get('apiPrefix')!='/__backend':raise ValueError('Frontend version mismatch')
            for name in manifest['files']:
                target=application/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(source.read(name))
        verify(archive,application)
        (packaged/'release-manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
        (packaged/'stage-origin.json').write_text(json.dumps(origin,indent=2),encoding='utf-8')
        # Same-volume rename publishes only the fully verified directory.
        if packaged.resolve().parent!=temporary.resolve() or temporary.resolve().parent!=incoming.resolve():raise ValueError('Unsafe staging path')
        packaged.rename(destination)
    return {**report,'status':'artifact-staged','fileCount':len(manifest['files'])}


def verify_kit(folder):
    manifest=json.loads((folder/'stage-kit-manifest.json').read_text(encoding='utf-8'))
    for name,digest in manifest['files'].items():
        if Path(name).name!=name or '/' in name or '\\' in name:raise ValueError('Unsafe kit filename')
        if hashlib.sha256((folder/name).read_bytes()).hexdigest()!=digest:raise ValueError('Stage kit integrity failure')
    return manifest['commit']


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--root',type=Path,required=True)
    args=parser.parse_args();folder=Path(__file__).resolve().parent
    report={'schema':1,'mode':'stage-only','productionEnabled':False,'databaseAccessed':False}
    config=None;verified=False
    try:
        report['phase']='kit-integrity'
        report['agentCommit']=verify_kit(folder)
        config=json.loads((folder/'stage-project.json').read_text(encoding='utf-8'))
        verified=True
        report.update(stage(args.root,config,progress=lambda phase:report.update(phase=phase)))
    except GithubFailure as error:report.update(status='github-access-failed',httpStatus=error.status)
    except Exception as error:report.update(status='stage-failed',errorType=type(error).__name__)
    if verified and config.get('applicationPath'):
        print('Checking database endpoints read-only; passwords and business records are omitted...',flush=True)
        try:
            from db_connection_probe import diagnose
            diagnostics=diagnose(config['applicationPath'],config.get('diagnosticEndpoints',[]))
            report.update(databaseDiagnostics=diagnostics,databaseAccessed=diagnostics['databaseAccessed'],databaseModified=False)
        except Exception as error:report['databaseDiagnostics']={'status':'diagnostic-failed','errorType':type(error).__name__}
    (folder/'stage-report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print('Result: '+report['status']+'. Send stage-report.json. No production deployment was performed.')
    if report['status'] not in ('artifact-staged','already-staged'):raise SystemExit(1)


if __name__=='__main__':main()
