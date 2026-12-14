"""Atomic frontend-only switch after byte-for-byte backend compatibility checks."""
import hashlib
import json
import os
from pathlib import Path
import shutil
from uuid import uuid4

from backup_application_state import digest
from vm_candidate_rehearsal import call


def replace_json(path,value):
    temporary=path.with_suffix('.tmp-'+uuid4().hex)
    temporary.write_text(json.dumps(value,indent=2),encoding='utf-8');os.replace(temporary,path)


def apply(root,kit,active):
    root=Path(root);kit=Path(kit);spec=json.loads((kit/'frontend-patch.json').read_text(encoding='utf-8-sig'))
    runtime=Path(active['activeRuntime'])
    for name,expected in spec['unchangedFiles'].items():
        path=(runtime/name).resolve()
        if not path.is_relative_to(runtime.resolve()) or digest(path)!=expected:raise ValueError('Frontend patch backend compatibility mismatch')
    control=runtime/'deploy-cicd/frontend.json';before=json.loads(control.read_text(encoding='utf-8-sig'))
    if before['commit']==spec['commit']:return {'status':'frontend-already-updated','commit':spec['commit'],'build':before['build']}
    target=root/('frontend-'+spec['commit'][:12]+'-'+uuid4().hex)
    target.mkdir()
    shutil.copytree(kit/'frontend-build',target/'build')
    for name,expected in spec['buildFiles'].items():
        if digest(target/'build'/name)!=expected:raise ValueError('Frontend build integrity mismatch')
    saved=root/'operations/frontend-before-update.json'
    saved.write_text(json.dumps({'pointer':before,'active':active},indent=2),encoding='utf-8')
    after={**before,'commit':spec['commit'],'build':str(target/'build'),
           'previousBuilds':[before['build'],*before.get('previousBuilds',[])][:2]}
    replace_json(control,after)
    try:
        status,version,_=call(3000,'/__release',timeout=10)
        page,_,headers=call(3000,'/',timeout=10)
        if status!=200 or version.get('commit')!=spec['commit'] or page!=200 or headers.get('x-release-commit')!=spec['commit']:
            raise ValueError('Frontend switch health check failed')
        active.update(frontendCommit=spec['commit'],frontendBuild=str(target/'build'))
        replace_json(root/'active-production.json',active)
    except Exception:
        replace_json(control,before)
        raise
    return {'status':'frontend-updated','commit':spec['commit'],'build':str(target/'build'),'backendRestarted':False}
