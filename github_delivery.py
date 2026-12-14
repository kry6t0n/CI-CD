"""Pull explicitly dispatched private-repository frontend releases. No shell commands from requests."""
import json
from pathlib import Path
import re
import shutil
import tempfile
import time
from uuid import uuid4

from stage_novotent_release import run_gh,stage
from production_frontend_patch import apply,replace_json
from operations_integrity import inventory,compare
from operations_mail import Outbox,settings
from production_watchdog import health,save


def status(gh,repo,sha,run,state,description):
    run_gh(gh,['api','repos/'+repo+'/statuses/'+sha,'--method','POST','-f','state='+state,
        '-f','context=vm-delivery/'+str(run),'-f','description='+description[:130],
        '-f','target_url=https://github.com/'+repo+'/actions/runs/'+str(run)])


def execute(root,request,cfg):
    root=Path(root);ops=root/'operations'
    active=json.loads((root/'active-production.json').read_text(encoding='utf-8-sig'))
    config={'repository':cfg['repository'],'branch':cfg['branch']}
    outcome=stage(root,config)
    if outcome.get('status') not in ('already-staged','artifact-staged'):raise ValueError('Requested artifact is not ready')
    if outcome['commit']!=request['commit'] or outcome['runId']!=request['runId']:raise ValueError('A newer release exists; request must be repeated')
    staged=next((root/'incoming').glob('run-'+str(outcome['runId'])+'-artifact-*'))
    release=json.loads((staged/'release-manifest.json').read_text(encoding='utf-8-sig'))
    runtime=Path(active['activeRuntime']);baseline=json.loads((ops/'integrity-baseline.json').read_text(encoding='utf-8-sig'))
    secrets=[v for k,v in settings(cfg['source']).items() if any(s in k for s in ('PASSWORD','SECRET','TOKEN','KEY'))]
    for entry in baseline.values():
        if entry.get('control'):continue
        if compare(entry['files'],inventory(entry['root'],secrets)):raise ValueError('Manual file changes require review before delivery')
    # Every deployed non-frontend byte must match; backend/template upgrades are blocked.
    import hashlib
    for name,digest in release['files'].items():
        if name.startswith('build/'):continue
        if hashlib.sha256((runtime/name).read_bytes()).hexdigest()!=digest:raise ValueError('Release changes backend or templates; frontend delivery blocked')
    mode=request['mode']
    if mode=='check':return {'status':'release-verified','commit':release['commit'],'productionChanged':False}
    work=ops/('delivery-'+uuid4().hex);work.mkdir()
    pointer=runtime/'deploy-cicd/frontend.json';before=json.loads(pointer.read_text(encoding='utf-8-sig'))
    # These are the only mutable files in a frontend-only update. Data stores are untouched.
    save(work/'before.json',{'pointer':before,'active':active,'baseline':baseline})
    shutil.copytree(staged/'application/build',work/'frontend-build')
    save(work/'frontend-patch.json',{'commit':release['commit'],'unchangedFiles':{n:h for n,h in release['files'].items() if not n.startswith('build/')},
        'buildFiles':{n[6:]:h for n,h in release['files'].items() if n.startswith('build/')}})
    try:
        result=apply(root,work,active)
        if not health(release['commit'],runtime=runtime):raise ValueError('Signed API health check failed')
        if mode=='rehearsal':raise RehearsalRollback('Requested controlled frontend rollback')
        baseline['active']['files']=inventory(runtime,secrets)
        baseline['frontend']={'root':str(Path(result['build']).parent),'commit':release['commit'],'files':inventory(Path(result['build']).parent,secrets)}
        save(ops/'integrity-baseline.json',baseline)
        return {'status':result['status'],'commit':release['commit'],'productionChanged':True,'backupVerified':True,'backendRestarted':False}
    except Exception as error:
        replace_json(pointer,before);replace_json(root/'active-production.json',json.loads((work/'before.json').read_text(encoding='utf-8-sig'))['active'])
        if not health(before['commit'],runtime=runtime):raise RuntimeError('Previous frontend did not pass health check after rollback')
        box=Outbox(ops)
        box.enqueue('rollback',str(request['runId']),'Проверенный интерфейс восстановлен. Backend и база не перезапускались. До: '+before['commit']+'; кандидат: '+release['commit'])
        if not isinstance(error,RehearsalRollback):
            box.enqueue('update-failed',str(request['runId']),'Ошибка обновления: '+type(error).__name__+'. Рабочий интерфейс восстановлен.')
            raise
        return {'status':'frontend-rollback-verified','commit':before['commit'],'productionChanged':False,'backupVerified':True,'backendRestarted':False}


class RehearsalRollback(Exception):pass


def poll(root):
    root=Path(root);ops=root/'operations';path=ops/'delivery-config.json'
    if not path.exists():return
    cfg=json.loads(path.read_text(encoding='utf-8-sig'))
    gh=json.loads((root/'tools.json').read_text(encoding='utf-8-sig'))['gh'];repo=cfg['repository']
    if not re.fullmatch(r'[\w.-]+/[\w.-]+',repo):raise ValueError('Invalid repository')
    statefile=ops/'delivery-state.json';state=json.loads(statefile.read_text(encoding='utf-8-sig')) if statefile.exists() else {'runs':{}}
    listing=json.loads(run_gh(gh,['api','repos/'+repo+'/actions/runs?event=workflow_dispatch&per_page=15']))
    runs=[r for r in listing['workflow_runs'] if r['path']=='.github/workflows/release.yml' and r['head_branch']==cfg['branch'] and r['status']=='completed' and r['conclusion']=='success']
    for run in sorted(runs,key=lambda r:r['id'],reverse=True):
        identity=str(run['id'])
        if identity in state['runs']:continue
        if run['actor']['login'] not in cfg['allowedActors']:continue
        artifacts=json.loads(run_gh(gh,['api','repos/'+repo+'/actions/runs/'+identity+'/artifacts']))
        found=[a for a in artifacts['artifacts'] if a['name']=='novotent-delivery-request' and not a['expired']]
        if not found:continue
        # Prevent replay of old requests when the agent is first installed.
        if run['created_at']<cfg['acceptAfter']:continue
        status(gh,repo,run['head_sha'],run['id'],'pending','VM received request; checking verified artifact')
        state['runs'][identity]={'status':'processing'};save(statefile,state)
        try:
            with tempfile.TemporaryDirectory(dir=ops,prefix='request-') as folder:
                run_gh(gh,['run','download',identity,'--repo',repo,'--name','novotent-delivery-request','--dir',folder])
                request=json.loads((Path(folder)/'request.json').read_text(encoding='utf-8-sig'))
            if request['runId']!=run['id'] or request['commit']!=run['head_sha'] or request['mode'] not in ('check','rehearsal','frontend'):raise ValueError('Invalid request')
            result=execute(root,request,cfg)
            state['runs'][identity]=result;save(statefile,state)
            status(gh,repo,run['head_sha'],run['id'],'success',result['status'])
        except Exception as error:
            state['runs'][identity]={'status':'delivery-failed','errorType':type(error).__name__};save(statefile,state)
            Outbox(ops).enqueue('update-failed',identity,'Не удалось выполнить запрос GitHub '+identity+'. Ошибка: '+type(error).__name__+'. Смотрите статус vm-delivery в GitHub.')
            status(gh,repo,run['head_sha'],run['id'],'failure','delivery-failed: '+type(error).__name__)
        break
