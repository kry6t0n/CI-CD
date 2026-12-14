"""Package a private first-rollout kit from a successful, explicit VM rehearsal."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile


def package(rehearsal_kit,report,output):
    toolkit=Path(__file__).resolve().parent
    commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=toolkit,text=True).strip()
    with zipfile.ZipFile(rehearsal_kit) as archive:
        config=json.loads(archive.read('vm-rehearsal-config.json'))
    gate=json.loads(Path(report).read_text(encoding='utf-8-sig'))
    if gate.get('status')!='vm-candidate-and-rollback-verified' or gate.get('nativeExcelCalculationsChecked',0)<2:
        raise ValueError('Successful VM rehearsal with native Excel required')
    if gate.get('productionEnabled') or not gate.get('testProcessesStopped') or not gate.get('testPostgresStopped'):
        raise ValueError('Rehearsal processes must be stopped')
    names=('production_bootstrap.py','production_backend_entry.py','link_production_directory.ps1',
           'novotent_gateway.cjs','backup_application_state.py','verify_database_backup.py',
           'vm_candidate_rehearsal.py','probe_native_init.py','operations_mail.py','operations_integrity.py',
           'production_watchdog.py','owned_excel.py')
    files={name:subprocess.check_output(['git','show',commit+':'+name],cwd=toolkit) for name in names}
    config={k:config[k] for k in ('root','dependencySource','stagedRelease','serverFiles')}
    files['production-config.json']=json.dumps(config,indent=2).encode('utf-8')
    files['verified-vm-report.json']=json.dumps(gate,indent=2).encode('utf-8')
    project=config['dependencySource']
    files['UPDATE-PROD.cmd']=(f'@echo off\r\n"{project}\\.venv\\Scripts\\python.exe" "%~dp0production_bootstrap.py" --config "%~dp0production-config.json"\r\npause\r\n').encode('utf-8')
    files['READ-ME.txt']=(
        'ОБНОВЛЕНИЕ АВТОРАСЧЁТКИ ПОСЛЕ УСПЕШНОЙ РЕПЕТИЦИИ НА ВМ\r\n\r\n'
        '1. Распакуйте весь архив в новую папку на Windows-ВМ. Не запускайте из ZIP.\r\n'
        '2. Дождитесь окончания расчётов сотрудников. В окне старого запуска нажмите Ctrl+C. '
        'Excel вручную не закрывайте. Если рабочие порты заняты, установщик остановится, не завершая старые процессы.\r\n'
        '3. Запустите UPDATE-PROD.cmd от администратора. Дождитесь production-updated. '
        'Резервное копирование и проверка восстановления могут занять несколько минут.\r\n'
        '4. Откройте прежний адрес сайта с портом 3000 и обновите страницу. '
        'Новое окно оставьте открытым: оно поддерживает работу приложения. Выход из RDP без выхода из учётной записи допустим.\r\n'
        '5. Отправьте только production-update-report.json из этой папки. '
        'Конфиги, логи и резервные копии не отправляйте.\r\n\r\n'
        'Установщик сверяет файлы с проверенной версией, создаёт свежую копию БД и проверяет её восстановление '
        'в отдельном локальном PostgreSQL; копирует чаты, вложения, настройки и ключ сессии. '
        'Оригинальный проект не перезаписывается. Новый запуск использует отдельную папку с готовой сборкой интерфейса. '
        'Чаты, вложения и ключ сессии сохраняются в прежней папке проекта через ссылки. Не удаляйте старый проект.\r\n'
        'Перед допуском сотрудников проверяются версия интерфейса, вход администратора, списки отделов и чаты. '
        'Если новая версия не запустилась, автоматически запускается проверенная предыдущая версия '
        '(production-rolled-back). Данные БД при этом не откатываются.\r\n'
        'Если написано production-update-blocked, отправьте отчёт; при необходимости прежнюю программу можно '
        'запустить прежним способом из оригинальной папки. Не запускайте две версии одновременно.\r\n'
        'Это первый управляемый запуск. Автозапуск после перезагрузки, дальнейшие автоматические обновления '
        'и уведомления разработчику этим комплектом не включаются. Настройки обычной почты приложения сохраняются.\r\n'
    ).encode('utf-8-sig')
    manifest={'schema':1,'commit':commit,'candidateCommit':gate['candidateCommit'],
              'files':{n:hashlib.sha256(b).hexdigest() for n,b in files.items()}}
    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
        for name,content in files.items():archive.writestr(name,content)
        archive.writestr('production-kit-manifest.json',json.dumps(manifest,indent=2))
    print(json.dumps({'files':len(files)+1,'bytes':output.stat().st_size,
                      'candidateCommit':gate['candidateCommit'],
                      'sha256':hashlib.sha256(output.read_bytes()).hexdigest()}))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    for name in ('rehearsal-kit','report','output'):p.add_argument('--'+name,type=Path,required=True)
    a=p.parse_args();package(a.rehearsal_kit,a.report,a.output)
