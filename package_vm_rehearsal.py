"""Package a private VM rehearsal using previously verified artifacts and backups."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile

from novotent_release import verify


def package(project,root,database_backup,state_backup,staged,source_repo,previous_artifact,postgres_kit,output):
    toolkit=Path(__file__).resolve().parent
    commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=toolkit,text=True).strip()
    names=('vm_candidate_rehearsal.py','vm_candidate_child.py','backup_application_state.py',
           'verify_database_backup.py','probe_native_init.py','novotent_gateway.cjs',
           'rebuild_snapshot_frontend.py','build_network_guard.cjs','inspect_production_processes.ps1','owned_excel.py')
    files={name:subprocess.check_output(['git','show',commit+':'+name],cwd=toolkit) for name in names}
    old=verify(previous_artifact);oldcommit=old['commit'];source_repo=Path(source_repo)
    tracked=subprocess.check_output(['git','ls-tree','-r','-z','--name-only',oldcommit,'--','src','public','package.json','package-lock.json'],cwd=source_repo).decode('utf-8').strip('\0').split('\0')
    sources={}
    for name in tracked:
        content=subprocess.check_output(['git','show',oldcommit+':'+name],cwd=source_repo)
        normalize=Path(name).suffix.lower() in ('.js','.jsx','.ts','.tsx','.css','.scss','.html','.json','.txt','.svg','.md','.webmanifest')
        if normalize:content=content.replace(b'\r\n',b'\n')
        sources[name]={'sha256':hashlib.sha256(content).hexdigest(),'normalizeLf':normalize}
    files['previous-frontend.json']=json.dumps({'commit':oldcommit,'sourceFiles':sources},indent=2).encode()
    with zipfile.ZipFile(previous_artifact) as archive:
        for name in old['files']:
            if name.startswith('build/'):files['previous-build/'+name[6:]]=archive.read(name)
    if Path(postgres_kit).suffix.lower()=='.json':
        serverfiles=json.loads(Path(postgres_kit).read_text(encoding='utf-8'))['serverFiles']
    else:
        with zipfile.ZipFile(postgres_kit) as archive:
            pg=json.loads(archive.read('backup-kit-manifest.json'))
        serverfiles={n[len('postgresql-13-test/'):]:h for n,h in pg['files'].items() if n.startswith('postgresql-13-test/')}
    files['vm-rehearsal-config.json']=json.dumps({'root':str(root),'databaseBackup':str(database_backup),
        'stateBackup':str(state_backup),'stagedRelease':str(staged),'serverFiles':serverfiles,'dependencySource':str(project)},indent=2).encode()
    files['TEST-CANDIDATE.cmd']=(f'@echo off\r\n"{project}\\.venv\\Scripts\\python.exe" "%~dp0vm_candidate_rehearsal.py" --config "%~dp0vm-rehearsal-config.json"\r\npause\r\n').encode('utf-8')
    files['READ-ME.txt']=('Запустите TEST-CANDIDATE.cmd. Верните только vm-rehearsal-report.json. '
        'Рабочие базы не открываются: используется дамп и копии из ранее проверенных резервных папок. '
        'Тест создаёт отдельный PostgreSQL и два backend на случайных локальных портах, затем проверяет интерфейс, '
        'списки отделов, чаты, два расчёта через Excel, остановку кандидата и возврат предыдущего backend и интерфейса. '
        'Все созданные процессы завершаются. Рабочие порты, nginx и текущая установка не меняются. '
        'Папка vm-rehearsal и логи содержат копии рабочих данных и секреты тестового стенда — их не отправляйте. '
        'Если старая сборка отличается от фактических исходников копии, она собирается заново в отдельной папке без сети '
        'с копией установленных зависимостей. Первый запуск может занять несколько минут. '
        'Рабочие процессы дополнительно проверяются только чтением для подготовки последующего обновления прода. '
        'Сам этот комплект прод не переключает.').encode('utf-8-sig')
    manifest={'schema':1,'commit':commit,'files':{n:hashlib.sha256(b).hexdigest() for n,b in files.items()}}
    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
        for name,content in files.items():archive.writestr(name,content)
        archive.writestr('rehearsal-kit-manifest.json',json.dumps(manifest,indent=2))
    print(json.dumps({'bytes':output.stat().st_size,'files':len(files)+1,'sha256':hashlib.sha256(output.read_bytes()).hexdigest()}))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    for name in ('project','root','database-backup','state-backup','staged','source-repo','previous-artifact','postgres-kit','output'):p.add_argument('--'+name,required=True)
    a=p.parse_args();package(a.project,a.root,a.database_backup,a.state_backup,a.staged,a.source_repo,a.previous_artifact,a.postgres_kit,a.output)
