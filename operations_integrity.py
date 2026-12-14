"""Inventory only managed program files, templates and configuration, never live data."""
import difflib
import hashlib
import json
import os
from pathlib import Path

from operations_mail import redact

SKIP={'.git','.venv','node_modules','.calc-audit','tzv5_files','__pycache__','deploy-cicd'}
ROOT_FILES={'package.json','package-lock.json','.env','.env_global'}
CODE_ROOTS={'src','public','scripts','backend','build'}
RUNTIME_SKIP={'uploads','outputs','generated','temp','tmp','data','logs','test-results','work'}


def inventory(runtime,secrets=()):
    root=Path(runtime);found={}
    for parent,dirs,files in os.walk(root,followlinks=False):
        relative=Path(parent).relative_to(root)
        dirs[:]=[d for d in dirs if d not in SKIP and not d.startswith('.') and
                 (relative!=Path('.') or d in CODE_ROOTS) and
                 not (relative.as_posix()=='backend/modules' and d=='backups') and
                 not (relative.parts and relative.parts[0]=='backend' and d in RUNTIME_SKIP) and
                 not (Path(parent)/d).is_symlink() and not getattr((Path(parent)/d).lstat(),'st_file_attributes',0)&0x400]
        for name in files:
            if name.startswith('~$'):continue
            p=Path(parent)/name;rel=p.relative_to(root).as_posix()
            if relative==Path('.') and name not in ROOT_FILES:continue
            if p.suffix.lower() in ('.pyc','.log','.sqlite','.sqlite3','.db','.bak') or name.endswith(('-wal','-shm')):continue
            if p.is_symlink() or getattr(p.lstat(),'st_file_attributes',0)&0x400:raise ValueError('Unexpected file link')
            data=p.read_bytes();entry={'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data)}
            if p.suffix.lower() in ('.py','.js','.jsx','.ts','.tsx','.css','.html','.json','.ps1','.cjs','.cmd') and len(data)<200000 and not name.startswith('.env') and 'secret' not in name.lower():
                entry['text']=redact(data.decode('utf-8',errors='replace'),secrets)
            found[rel]=entry
    # Launcher and gateway are managed code, but health-auth and ready are generated.
    for name in ('backend_entry.py','novotent_gateway.cjs','frontend.json'):
        p=root/'deploy-cicd'/name
        if p.is_file():
            data=p.read_bytes();found['deploy-cicd/'+name]={'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data),'text':redact(data.decode('utf-8'),secrets)}
    return found


def compare(before,after):
    changes=[]
    for name in sorted(before.keys()|after.keys()):
        old=before.get(name,{});new=after.get(name,{})
        if old.get('sha256')==new.get('sha256'):continue
        item={'file':name,'before':{k:v for k,v in old.items() if k!='text'},'after':{k:v for k,v in new.items() if k!='text'}}
        if 'text' in old and 'text' in new and not name.startswith('build/'):
            diff=list(difflib.unified_diff(old['text'].splitlines(),new['text'].splitlines(),fromfile='До',tofile='После',lineterm=''))
            item['diff']='\n'.join(diff[:100])[:14000]
        changes.append(item)
    return changes


def signature(changes):
    return hashlib.sha256(json.dumps(changes,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def control_inventory(root,secrets=()):
    result={}
    for path in Path(root).iterdir():
        if path.is_file() and path.suffix in ('.py','.ps1','.cjs'):
            data=path.read_bytes();result[path.name]={'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data),'text':redact(data.decode('utf-8'),secrets)}
    return result


def approve_deployment(root,report):
    from operations_mail import settings
    from production_watchdog import save
    root=Path(root);ops=root/'operations'
    if not (ops/'config.json').exists():return
    cfg=json.loads((ops/'config.json').read_text(encoding='utf-8-sig'))
    values=settings(cfg['source']);secrets=[v for k,v in values.items() if any(s in k for s in ('PASSWORD','SECRET','TOKEN','KEY'))]
    path=ops/'integrity-baseline.json';baselines=json.loads(path.read_text(encoding='utf-8'))
    for label,folder in (('active',Path(report['activeRuntime'])),('previous',Path(report['workspace'])/'previous')):
        baselines[label]={'root':str(folder),'commit':report['activeCommit'] if label=='active' else report.get('previousCommit',''),
                          'files':inventory(folder,secrets)}
    baselines.pop('frontend',None)
    save(path,baselines)
