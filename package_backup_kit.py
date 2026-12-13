"""Package committed verifier plus portable test binaries; no application data."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile


def package(server,project,root,output,license_file):
    base=Path(__file__).resolve().parent;server=Path(server).resolve()
    if not (server/'.native-pg-test-only').is_file():raise ValueError('Unmarked fixture')
    commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=base,text=True).strip()
    files={name:subprocess.check_output(['git','show',commit+':'+name],cwd=base)
           for name in ('verify_database_backup.py','probe_native_init.py')}
    for path in server.rglob('*'):
        if not path.is_file():continue
        relative=path.relative_to(server).as_posix()
        if not (relative=='.native-pg-test-only' or relative.startswith(('bin/','lib/','share/'))):continue
        if path.is_symlink():raise ValueError('Unexpected fixture link')
        files['postgresql-13-test/'+relative]=path.read_bytes()
    for name in ('postgres.exe','pg_ctl.exe','initdb.exe','psql.exe','pg_dump.exe','pg_restore.exe'):
        if 'postgresql-13-test/bin/'+name not in files:raise ValueError('Incomplete native test server')
    files['postgresql-13-test/server_license.html']=Path(license_file).read_bytes()
    files['backup-config.json']=json.dumps({'project':str(project),'root':str(root)},indent=2).encode()
    files['VERIFY-BACKUP.cmd']=(f'@echo off\r\n"{project}\\.venv\\Scripts\\python.exe" "%~dp0verify_database_backup.py" --config "%~dp0backup-config.json"\r\npause\r\n').encode('utf-8')
    files['READ-ME.txt']=('Запустите VERIFY-BACKUP.cmd из распакованной папки. Программа читает основную БД, делает снимок '
        'и восстанавливает его в новый временный PostgreSQL только на localhost. Рабочий сайт не останавливается. '
        'Пришлите только backup-report.json. Дамп и папку backup-check никому не отправляйте: они содержат рабочие данные. '
        'Это проверка копии PostgreSQL, а не полный резерв приложения: роли, права, чаты, вложения и настройки ещё не включены.').encode('utf-8-sig')
    manifest={'schema':1,'commit':commit,'files':{name:hashlib.sha256(data).hexdigest() for name,data in files.items()}}
    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
        for name,data in files.items():archive.writestr(name,data)
        archive.writestr('backup-kit-manifest.json',json.dumps(manifest,indent=2))
    print(json.dumps({'files':len(files)+1,'bytes':output.stat().st_size,'sha256':hashlib.sha256(output.read_bytes()).hexdigest()}))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for name in ('server','project','root','output','license-file'):parser.add_argument('--'+name,required=True)
    args=parser.parse_args();package(args.server,args.project,args.root,args.output,args.license_file)
