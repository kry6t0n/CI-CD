"""Create the small, read-only VM staging kit from committed toolkit sources."""
import argparse
import hashlib
import json
import ipaddress
from pathlib import Path
import re
import subprocess
import zipfile

ROOT=Path(__file__).resolve().parent
FILES=('STAGE-RELEASE.cmd','stage_novotent_release.py','novotent_release.py','db_connection_probe.py')


def package(repo,branch,output,endpoints=()):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repo):raise ValueError('Invalid repository')
    commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    files={name:subprocess.check_output(['git','show',commit+':'+name],cwd=ROOT) for name in FILES}
    probes=[]
    for value in endpoints:
        host,port=value.rsplit(':',1);probes.append({'host':str(ipaddress.ip_address(host)),'port':int(port)})
    files['stage-project.json']=json.dumps({'repository':repo,'branch':branch,'workflow':'.github/workflows/release.yml',
         'applicationPath':r'C:\Novotent-release-64d91af','diagnosticEndpoints':probes},indent=2).encode()
    files['READ-ME.txt']=('Распакуйте комплект в отдельную папку на Windows-ВМ. Запустите STAGE-RELEASE.cmd. Пришлите stage-report.json. '
        'Программа скачивает и проверяет пакет из GitHub и проверяет соединения с БД в режиме чтения. '
        'Она не запускает новую версию, не перезапускает рабочий сайт и не изменяет данные. '
        'Отчёт содержит адреса и категории ошибок, но не пароли и не записи расчётов. Сохраните эту папку для следующих проверок.').encode('utf-8-sig')
    manifest={'schema':1,'commit':commit,'files':{name:hashlib.sha256(data).hexdigest() for name,data in files.items()}}
    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
        for name,data in files.items():archive.writestr(name,data)
        archive.writestr('stage-kit-manifest.json',json.dumps(manifest,indent=2))
    with zipfile.ZipFile(output) as archive:
        if archive.testzip():raise ValueError('Invalid stage kit')
    print(json.dumps({'commit':commit,'files':len(files)+1,'bytes':output.stat().st_size,'sha256':hashlib.sha256(output.read_bytes()).hexdigest()}))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--repo',required=True);parser.add_argument('--branch',required=True);parser.add_argument('--output',required=True)
    parser.add_argument('--probe-endpoint',action='append',default=[])
    args=parser.parse_args();package(args.repo,args.branch,args.output,args.probe_endpoint)
