"""Read-only component plan from exact Git trees. Never executes deployment."""
import argparse
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys

RULES_PATH=Path(__file__).with_name('release_rules.json')


def git(repo,*args):
    return subprocess.check_output(['git','-c','core.quotepath=false','-C',str(repo),*args],stderr=subprocess.PIPE)


def matches(path, patterns):
    return any(path==pattern or path.startswith(pattern) for pattern in patterns)


def nonruntime(path):
    parts=PurePosixPath(path).parts
    name=parts[-1].lower()
    if path.startswith('src/app/') and '.test.' not in name and '.spec.' not in name:
        return False  # A Next.js route named "test" is still application code.
    return (any(part in ('tests','test','__tests__') for part in parts)
            or name.startswith(('test_','test-','test.')) or '.test.' in name or name.endswith(('_test.py','-test.ps1')))


def untracked_source_count(repo):
    paths=git(repo,'ls-files','--others','--exclude-standard','-z').decode('utf-8').split('\0')
    suffixes={'.py','.js','.jsx','.ts','.tsx','.cs','.json','.yaml','.yml','.toml','.ps1','.sh'}
    return sum(1 for p in paths if p and not p.startswith(('outputs/','artifacts/','data/','backups/','.local/'))
               and (PurePosixPath(p).suffix in suffixes or PurePosixPath(p).name.startswith('Dockerfile') or p.endswith('.env.example')))


def plan(project, paths, rules=None):
    rules=rules or json.loads(RULES_PATH.read_text(encoding='utf-8'))
    if rules.get('production_enabled') is not False:
        raise ValueError('Production release planning is disabled in this pilot')
    profile=rules['projects'][project]
    for rule in profile['rules']:
        if not set(rule['components'])<=set(profile['components']):
            raise ValueError('Unknown component in release rules')
    components=set();checks=set();review=set();unknown=[];ignored=[]
    for raw in sorted(set(paths)):
        path=raw.replace('\\','/')
        parts=PurePosixPath(path).parts
        if not parts or PurePosixPath(path).is_absolute() or '..' in parts or ':' in path:
            raise ValueError('Invalid repository-relative path')
        lower=path.lower()
        if lower.startswith(('outputs/','artifacts/','backups/','data/','voice/output/')):
            review.add('runtime-or-generated-data-in-diff');unknown.append(path);continue
        if path.startswith(('docs/','changes/')) or lower.endswith(('.md','.txt')) and not ('requirements' in lower or lower.endswith('cmakelists.txt')):
            ignored.append(path);continue
        if nonruntime(path):
            checks.add('affected-test-suite');ignored.append(path);continue
        if path in ('.gitignore','.dockerignore'):
            checks.add('package-content-and-secret-check');review.add('packaging-rules');continue
        found=False
        for rule in profile['rules']:
            if matches(path,rule['paths']) and not matches(path,rule.get('exclude',[])):
                found=True;components.update(rule['components']);checks.update(rule.get('checks',[]));review.update(rule.get('review',[]))
        if not found:unknown.append(path)
        if project=='novotent' and lower.endswith(('.xlsx','.xlsm','.xlam')):
            checks.update(('native-excel','department-transfer'));review.add('calculation-workbook-change')
        if any(word in lower for word in ('migration','schema','storage_crypto','storage-crypto')) or lower.endswith(('.sql','.gguf','.safetensors')):
            review.add('schema-encryption-or-model-change');checks.add('full-project-smoke')
    if unknown:
        components.update(profile['components']);checks.add('full-project-smoke');review.add('unmapped-path')
    if components:
        checks.update(('readiness-before-and-after-switch','persistent-data-check','rollback'))
    return {'project':project,'production_enabled':False,'mode':'plan-only',
            'components':sorted(components),'checks':sorted(checks),'review_required':bool(review),
            'review_reasons':sorted(review),'unmapped_paths':unknown,'nonruntime_paths':ignored,
            'model_services_potentially_affected':sorted(c for c in components if c in ('voice-model','screen-model','report-model','image-worker','voice-diarizer'))}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--project',choices=['novotent','designer','transcriber'],required=True)
    parser.add_argument('--repo',type=Path,required=True)
    parser.add_argument('--base',required=True)
    parser.add_argument('--head',required=True)
    args=parser.parse_args()
    base=git(args.repo,'rev-parse','--verify','--end-of-options',args.base+'^{commit}').decode().strip()
    head=git(args.repo,'rev-parse','--verify','--end-of-options',args.head+'^{commit}').decode().strip()
    # Two exact trees, not a merge-base comparison. Includes deleted/renamed sides.
    paths=git(args.repo,'diff','--no-renames','--name-only','-z',base,head).decode('utf-8').strip('\0').split('\0')
    result=plan(args.project,filter(None,paths))
    result.update(base=base,head=head,
                  working_tree_dirty=bool(git(args.repo,'status','--porcelain','--untracked-files=no')),
                  untracked_source_files=untracked_source_count(args.repo))
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
