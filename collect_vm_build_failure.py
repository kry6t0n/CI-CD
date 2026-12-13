"""Read only the latest marked rehearsal build failure; never rebuild or deploy."""
import argparse
import json
from pathlib import Path
import re
import sys


def summarize(text):
    text=re.sub(r'\x1b\[[0-9;]*m','',text)
    lines=text.splitlines();result=[]
    for line in lines:
        value=line.strip()
        if not re.search(r'error|failed to compile|cannot find|can.t resolve|module not found|\bLine \d+:\d+:|no-undef|not defined|\bERR_[A-Z_]+|\bE(?:NOENT|ACCES|NOSPC)\b',value,re.I):continue
        if re.match(r'^(?:>|\d+\s*\|)',value):continue
        if re.search(r'password|secret|api.?key|authorization|bearer|cookie|credential',value,re.I):
            value='[credential-related diagnostic withheld]'
        else:
            value=re.sub(r'(?:[A-Za-z]:[\\/])[^\r\n"\']*','[local-path]',value)
            value=re.sub(r'https?://\S+','[url]',value)
            value=re.sub(r'\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b','[email]',value)
            value=re.sub(r'\b(?:\d{1,3}\.){3}\d{1,3}\b','[ip]',value)
            value=re.sub(r'\b(?:gh[pousr]_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+)\b','[token]',value)
        if value not in result:result.append(value[:600])
        if len(result)>=15:break
    return result


def collect(root,project):
    root=Path(root).resolve();project=Path(project).resolve()
    folders=[p for p in root.glob('vm-rehearsal-*') if p.is_dir() and not p.is_symlink()
             and (p/'.vm-rehearsal-only').is_file() and (p/'previous-frontend-build.log').is_file()]
    if not folders:raise ValueError('No marked build log found')
    work=max(folders,key=lambda p:(p/'previous-frontend-build.log').stat().st_mtime_ns)
    log=work/'previous-frontend-build.log'
    with log.open('rb') as stream:stream.seek(max(0,log.stat().st_size-256*1024));text=stream.read().decode('utf-8',errors='replace')
    config_names=('jsconfig.json','tsconfig.json','.babelrc','.babelrc.json','.babelrc.js','babel.config.js',
                  'config-overrides.js','.eslintrc','.eslintrc.json','.eslintrc.js','.browserslistrc')
    missing=[name for name in config_names if (project/name).is_file() and not (work/'previous'/name).is_file()]
    # Compare immutable backend payload hashes only; no source text or database rows are read.
    staged=list((root/'incoming').glob('*/release-manifest.json'))
    backend=None
    if staged:
        release_file=max(staged,key=lambda p:p.stat().st_mtime_ns)
        release=json.loads(release_file.read_text(encoding='utf-8'))
        states=list(root.glob('application-backup-*/private-manifest.json'))
        if states:
            state=json.loads(max(states,key=lambda p:p.stat().st_mtime_ns).read_text(encoding='utf-8'))
            relevant={n:h for n,h in release['files'].items() if n.startswith('backend/')}
            changed=[n for n,h in relevant.items() if state['files'].get('application/'+n)!=h]
            backend={'candidateCommit':release['commit'],'candidateBackendFiles':len(relevant),'differentOrAbsentFiles':changed}
    return {'status':'build-diagnostic-collected','productionChanged':False,'productionDatabaseAccessed':False,
            'pythonVersion':sys.version.split()[0],'workspace':str(work),'buildLogBytes':log.stat().st_size,
            'buildErrors':summarize(text),'missingRootBuildConfigs':missing,'backendComparison':backend}


def main():
    p=argparse.ArgumentParser();p.add_argument('--root',required=True);p.add_argument('--project',required=True);a=p.parse_args()
    try:report=collect(a.root,a.project)
    except Exception as error:report={'status':'diagnostic-failed','errorType':type(error).__name__,'productionChanged':False}
    target=Path(__file__).resolve().with_name('prod-build-diagnostic.json')
    target.write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8')
    print('Send prod-build-diagnostic.json. No rebuild, restart or production change was performed.')


if __name__=='__main__':main()
