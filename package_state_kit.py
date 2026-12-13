"""Package only committed backup tools and a generated private VM configuration."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile


def package(project,root,output):
    repo=Path(__file__).resolve().parent
    commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=repo,text=True).strip()
    files={name:subprocess.check_output(['git','show',commit+':'+name],cwd=repo)
           for name in ('backup_application_state.py','verify_database_backup.py','probe_native_init.py')}
    files['state-config.json']=json.dumps({'project':str(project),'root':str(root)},indent=2).encode()
    files['BACKUP-STATE.cmd']=(f'@echo off\r\n"{project}\\.venv\\Scripts\\python.exe" "%~dp0backup_application_state.py" --config "%~dp0state-config.json"\r\npause\r\n').encode('utf-8')
    files['READ-ME.txt']=('Распакуйте в отдельную папку и запустите BACKUP-STATE.cmd. Пришлите только state-backup-report.json. '
        'Комплект читает код приложения, настройки, ключ сессий, вложения ТЗ и базы чатов. '
        'Копии содержат пароли и рабочие данные: не отправляйте папку application-backup и private-manifest.json. '
        'Восстановление выполняется только в новую папку рядом с копией. Рабочий сайт не останавливается и не меняется. '
        'Это отдельные онлайн-копии; они пока не составляют единый синхронный снимок с PostgreSQL. '
        'Новая версия приложения этим комплектом не запускается.').encode('utf-8-sig')
    manifest={'schema':1,'commit':commit,'files':{n:hashlib.sha256(data).hexdigest() for n,data in files.items()}}
    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
        for name,data in files.items():archive.writestr(name,data)
        archive.writestr('state-kit-manifest.json',json.dumps(manifest,indent=2))
    print(json.dumps({'bytes':output.stat().st_size,'files':len(files)+1,'sha256':hashlib.sha256(output.read_bytes()).hexdigest()}))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for name in ('project','root','output'):parser.add_argument('--'+name,required=True)
    args=parser.parse_args();package(args.project,args.root,args.output)
