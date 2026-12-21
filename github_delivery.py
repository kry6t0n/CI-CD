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
    source_build = str(run).isdigit() and int(run) == int(sha[:12],16)
    target = 'https://github.com/'+repo+('/commit/'+sha if source_build else '/actions/runs/'+str(run))
    run_gh(gh,['api','repos/'+repo+'/statuses/'+sha,'--method','POST','-f','state='+state,
        '-f','context=vm-delivery/'+str(run),'-f','description='+description[:130],
        '-f','target_url='+target])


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


def queue_constructor(ops, state, request):
    heartbeat = ops / 'constructor-worker.json'
    if not heartbeat.exists() or not 0 <= time.time()-json.loads(heartbeat.read_text())['heartbeat'] < 20:
        raise ValueError('Excel worker offline')
    if any((ops / ('constructor-'+name+'.json')).exists() for name in ('pending','running')):
        raise ValueError('Previous attempt requires review')
    request = {**request, 'expires': time.time()+90}
    state['runs'][str(request['runId'])] = {'status':'waiting-worker', 'request':request}
    save(ops / 'delivery-state.json', state)
    save(ops / 'constructor-pending.json', request)


def collect_constructor(ops, state, gh, repo):
    for identity, entry in state['runs'].items():
        if entry['status']=='report-pending':
            result=entry['result'];request=entry['request']
            status(gh,repo,request['commit'],identity,'success' if entry['ok'] else 'failure',result['status'])
            state['runs'][identity]=result;save(ops/'delivery-state.json',state)
            return True
        if entry['status'] == 'preflight-complete':
            if (ops/'constructor-running.json').exists():return True
            request = {k:v for k,v in entry['request'].items() if k!='expires'}
            cfg=json.loads((ops/'delivery-config.json').read_text(encoding='utf-8-sig'))
            head=json.loads(run_gh(gh,['api','repos/'+repo+'/git/ref/heads/'+cfg['branch']]))['object']['sha']
            if head!=request['commit']:
                state['runs'][identity]={'status':'superseded'};save(ops/'delivery-state.json',state)
                status(gh,repo,request['commit'],identity,'failure','New main revision superseded this preflight')
                return True
            if entry['verification'].get('changedModules')==[]:
                request['mode']='frontend'
                result=execute(ops.parent,request,cfg)
                state['runs'][identity]={'status':'report-pending','request':request,'result':result,'ok':True}
                save(ops/'delivery-state.json',state)
                return True
            request['mode']='application-update'
            queue_constructor(ops,state,request)
            return True
        if entry['status'] != 'waiting-worker':
            continue
        request = entry['request']
        from constructor_worker import result_path
        path = result_path(ops, request)
        if path.exists():
            result = json.loads(path.read_text(encoding='utf-8'))
            if result['runId'] != request['runId'] or result['commit'] != request['commit']:
                raise ValueError('Worker result mismatch')
        elif time.time() > request['expires']:
            pending = ops / 'constructor-pending.json'
            try:
                pending.rename(ops / ('constructor-expired-'+identity+'.json'))
            except FileNotFoundError:
                if time.time() > request['expires']+1200 and not entry.get('alerted'):
                    Outbox(ops).enqueue('update-failed',identity,'Нет результата Excel более 20 минут. Проверьте окно агента. Повторный запуск заблокирован.')
                    status(gh,repo,request['commit'],identity,'failure','Excel worker timeout; inspect VM before retry')
                    entry['alerted']=True
                    save(ops / 'delivery-state.json', state)
                return True
            result = {'status':'worker-request-expired'}
            save(path, {**result,'runId':request['runId'],'commit':request['commit']})
        else:
            return True
        expected = {'constructor-check':'constructor-verified',
                    'constructor-update':'constructor-production-updated',
                    'application-check':'application-verified',
                    'application-update':'application-production-updated'}[request['mode']]
        ok = result['status']==expected
        if ok and request.get('automatic') and request['mode']=='application-check':
            state['runs'][identity]={'status':'preflight-complete','request':request,'verification':result}
            save(ops/'delivery-state.json',state)
            status(gh,repo,request['commit'],identity,'pending','Preflight passed; application update will follow')
            return True
        if not ok and result['status']=='worker-request-expired':
            Outbox(ops).enqueue('update-failed',identity,'Excel не принял запрос GitHub '+identity+'. Обновление не запускалось.')
        state['runs'][identity]={'status':'report-pending','request':request,'result':result,'ok':ok}
        save(ops/'delivery-state.json',state)
        status(gh,repo,request['commit'],identity,'success' if ok else 'failure',result['status'])
        state['runs'][identity] = result
        save(ops / 'delivery-state.json', state)
        return True
    return False


def automatic(root,ops,state,gh,cfg):
    if not cfg.get('automaticApplicationUpdates'):return False
    repo=cfg['repository']
    head=json.loads(run_gh(gh,['api','repos/'+repo+'/git/ref/heads/'+cfg['branch']]))['object']['sha']
    if cfg.get('buildProvider') == 'windows-source':
        active=json.loads((root/'active-production.json').read_text(encoding='utf-8-sig'))
        if active.get('activeCommit') == head and active.get('frontendCommit',head) == head:
            return True
        identity=str(int(head[:12],16))
        if identity in state['runs']:
            return True
        metadata=json.loads(run_gh(gh,['api','repos/'+repo+'/commits/'+head]))
        author=(metadata.get('committer') or {}).get('login')
        if author == 'web-flow' and metadata.get('commit',{}).get('verification',{}).get('verified'):
            author=(metadata.get('author') or {}).get('login')
        if str(author).casefold() not in {name.casefold() for name in cfg['allowedActors']}:
            state['runs'][identity]={'status':'unapproved-source-author'}
            save(ops/'delivery-state.json',state)
            return True
        for previous in {active['activeCommit'],active.get('frontendCommit',active['activeCommit'])}:
            comparison=json.loads(run_gh(gh,['api','repos/'+repo+'/compare/'+previous+'...'+head]))
            if comparison['status'] not in ('ahead','identical'):
                raise ValueError('Source revision does not include active release')
        heartbeat=ops/'constructor-worker.json'
        if not heartbeat.exists() or not 0 <= time.time()-json.loads(heartbeat.read_text())['heartbeat'] < 20:
            return True
        status(gh,repo,head,identity,'pending','Building master on Windows; production stays running')
        queue_constructor(ops,state,{'runId':int(identity),'commit':head,'mode':'application-check','automatic':True})
        return True
    listing=json.loads(run_gh(gh,['api','repos/'+repo+'/actions/runs?branch='+cfg['branch']+'&per_page=30']))
    eligible=[r for r in listing['workflow_runs'] if r.get('path')=='.github/workflows/release.yml'
              and r.get('head_branch')==cfg['branch'] and r.get('head_sha')==head
              and r.get('event') in ('push','workflow_dispatch') and r.get('created_at','')>=cfg['acceptAfter']]
    if not eligible:return False
    run=max(eligible,key=lambda r:r['id']);identity=str(run['id'])
    if identity in state['runs'] or run['actor']['login'] not in cfg['allowedActors']:return False
    if run['status']!='completed':return False
    if run['conclusion']!='success':
        Outbox(ops).enqueue('update-failed',identity,'Сборка главной ветки не прошла проверки. Рабочая версия не менялась. GitHub run '+identity)
        state['runs'][identity]={'status':'ci-not-successful'};save(ops/'delivery-state.json',state)
        return True
    active=json.loads((root/'active-production.json').read_text(encoding='utf-8-sig'))
    previous={active['activeCommit'],active.get('frontendCommit',active['activeCommit'])}
    if previous=={head}:
        state['runs'][identity]={'status':'already-current'};save(ops/'delivery-state.json',state);return True
    for commit in previous:
        result=json.loads(run_gh(gh,['api','repos/'+repo+'/compare/'+commit+'...'+head]))
        if result['status'] not in ('ahead','identical'):
            Outbox(ops).enqueue('update-failed',identity,'Главная ветка не включает работающую версию. Автоматический откат на старый код заблокирован. До: '+commit+'; кандидат: '+head)
            state['runs'][identity]={'status':'ancestry-blocked'};save(ops/'delivery-state.json',state);return True
    heartbeat=ops/'constructor-worker.json'
    if not heartbeat.exists() or not 0 <= time.time()-json.loads(heartbeat.read_text())['heartbeat'] < 20:
        return True  # Wait for the interactive task to restart rather than lose the release.
    status(gh,repo,head,identity,'pending','Automatic release from the main branch; verifying on VM')
    queue_constructor(ops,state,{'runId':run['id'],'commit':head,'mode':'application-check','automatic':True})
    return True


def poll(root):
    root=Path(root);ops=root/'operations';path=ops/'delivery-config.json'
    if not path.exists():return
    cfg=json.loads(path.read_text(encoding='utf-8-sig'))
    gh=json.loads((root/'tools.json').read_text(encoding='utf-8-sig'))['gh'];repo=cfg['repository']
    if not re.fullmatch(r'[\w.-]+/[\w.-]+',repo):raise ValueError('Invalid repository')
    statefile=ops/'delivery-state.json';state=json.loads(statefile.read_text(encoding='utf-8-sig')) if statefile.exists() else {'runs':{}}
    if collect_constructor(ops,state,gh,repo):return
    if automatic(root,ops,state,gh,cfg):return
    listing=json.loads(run_gh(gh,['api','repos/'+repo+'/actions/runs?event=workflow_dispatch&per_page=15']))
    runs=[r for r in listing['workflow_runs'] if r['path']=='.github/workflows/release.yml' and r['head_branch']==cfg['branch'] and r['status']=='completed' and r['conclusion']=='success']
    for run in sorted(runs,key=lambda r:r['id'],reverse=True):
        identity=str(run['id'])
        if identity in state['runs']:continue
        if run['actor']['login'] not in cfg['allowedActors']:continue
        if run['created_at']<cfg['acceptAfter']:continue
        artifacts=json.loads(run_gh(gh,['api','repos/'+repo+'/actions/runs/'+identity+'/artifacts']))
        found=[a for a in artifacts['artifacts'] if a['name']=='novotent-delivery-request' and not a['expired']]
        if not found:continue
        status(gh,repo,run['head_sha'],run['id'],'pending','VM received request; checking verified artifact')
        state['runs'][identity]={'status':'processing'};save(statefile,state)
        try:
            with tempfile.TemporaryDirectory(dir=ops,prefix='request-') as folder:
                run_gh(gh,['run','download',identity,'--repo',repo,'--name','novotent-delivery-request','--dir',folder])
                request=json.loads((Path(folder)/'request.json').read_text(encoding='utf-8-sig'))
            if request['runId']!=run['id'] or request['commit']!=run['head_sha']:raise ValueError('Invalid request')
            if request['mode'] in ('constructor-check','constructor-update','application-check','application-update'):
                if run.get('run_attempt')!=1 or run.get('triggering_actor',{}).get('login') not in cfg['allowedActors']:
                    raise ValueError('Fresh authorized dispatch required')
                from datetime import datetime
                if not 0 <= time.time()-datetime.fromisoformat(run['updated_at'].replace('Z','+00:00')).timestamp() < 900:
                    raise ValueError('Dispatch expired')
                queue_constructor(ops,state,request)
                return
            if request['mode'] not in ('check','rehearsal','frontend'):raise ValueError('Invalid request')
            result=execute(root,request,cfg)
            state['runs'][identity]=result;save(statefile,state)
            status(gh,repo,run['head_sha'],run['id'],'success',result['status'])
        except Exception as error:
            state['runs'][identity]={'status':'delivery-failed','errorType':type(error).__name__};save(statefile,state)
            reason='Excel worker offline' if str(error)=='Excel worker offline' else type(error).__name__
            Outbox(ops).enqueue('update-failed',identity,'Не удалось выполнить запрос GitHub '+identity+'. Ошибка: '+reason+'. Смотрите статус vm-delivery в GitHub.')
            status(gh,repo,run['head_sha'],run['id'],'failure','delivery-failed: '+reason)
        break
