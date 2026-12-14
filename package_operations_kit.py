"""Create an offline, private operations installer with an optional UI-only patch."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile

from novotent_release import verify


def package(production_report,rehearsal_kit,release,recipient,output):
    repo=Path(__file__).resolve().parent
    commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=repo,text=True).strip()
    approved=json.loads(Path(production_report).read_text(encoding='utf-8-sig'))
    if approved.get('status')!='production-updated' or not approved.get('productionEnabled'):raise ValueError('Verified production report required')
    with zipfile.ZipFile(rehearsal_kit) as archive:old=json.loads(archive.read('vm-rehearsal-config.json'))
    names=('install_production_operations.py','production_watchdog.py','operations_mail.py','operations_integrity.py',
           'production_frontend_patch.py','register_production_task.ps1','discover_update_reports.ps1','inspect_operations_task.ps1','production_bootstrap.py',
           'production_backend_entry.py','novotent_gateway.cjs','owned_excel.py','backup_application_state.py',
           'verify_database_backup.py','vm_candidate_rehearsal.py','verify_production_operations.py')
    files={name:subprocess.check_output(['git','show',commit+':'+name],cwd=repo) for name in names}
    cfg={'root':old['root'],'source':old['dependencySource'],'stagedRelease':old['stagedRelease'],'recipient':recipient}
    files['operations-install-config.json']=json.dumps(cfg,indent=2).encode('utf-8')
    files['verified-production-report.json']=json.dumps(approved,indent=2).encode('utf-8')
    project=cfg['source']
    files['INSTALL-OPERATIONS.cmd']=(f'@echo off\r\n"{project}\\.venv\\Scripts\\python.exe" "%~dp0install_production_operations.py" --kit "%~dp0."\r\npause\r\n').encode('utf-8')
    files['CHECK-AFTER-REBOOT.cmd']=(f'@echo off\r\n"{project}\\.venv\\Scripts\\python.exe" "%~dp0verify_production_operations.py" --root "{cfg["root"]}" --output "%~dp0operations-reboot-report.json"\r\npause\r\n').encode('utf-8')
    if release:
        manifest=verify(release)
        allowed={'src/components/TopBar.js'}
        spec={'commit':manifest['commit'],'unchangedFiles':{n:h for n,h in manifest['files'].items() if not n.startswith('build/') and n not in allowed},
              'buildFiles':{n[6:]:h for n,h in manifest['files'].items() if n.startswith('build/')}}
        with zipfile.ZipFile(release) as archive:
            for name in spec['buildFiles']:files['frontend-build/'+name]=archive.read('build/'+name)
        files['frontend-patch.json']=json.dumps(spec,indent=2).encode('utf-8')
    files['READ-ME.txt']=(
        'АВТОЗАПУСК И УВЕДОМЛЕНИЯ АВТОРАСЧЁТКИ\r\n\r\n'
        '1. Распакуйте архив целиком в новую папку на ВМ. Старый запуск пока не закрывайте.\r\n'
        '2. Запустите INSTALL-OPERATIONS.cmd от администратора.\r\n'
        '3. В окне Windows введите пароль текущей учётной записи ВМ. Он нужен Планировщику для запуска после перезагрузки '
        'без входа через RDP. Пароль не записывается в файлы и не отправляется в чат.\r\n'
        '4. Дождитесь результата и отправьте только operations-install-report.json.\r\n\r\n'
        'Установщик проверяет исходную версию, применяет небольшое обновление интерфейса: плашка продовых данных '
        'остаётся только у администратора. Backend и расчёты при этом не перезапускаются. Обновите страницу браузера.\r\n'
        'Затем отправляется одно тестовое письмо настроенному адресату через существующие SMTP-настройки проекта. '
        'Если SMTP недоступен, письмо остаётся в защищённой очереди. Статус отправки есть в отчёте; приём письма сервером '
        'не гарантирует его появления во входящих — проверьте также спам.\r\n'
        'В отдельном фоновом задании проверяется Excel: создаётся одноразовая книга, считается формула, файл '
        'сохраняется и повторно открывается. Рабочие книги и данные не используются. Если Excel не работает в этом режиме, '
        'автозапуск приложения не включается, но мониторинг и уведомления устанавливаются; действующий запуск сохраняется. '
        'В отчёте будет operations-installed-monitoring-only.\r\n'
        'Если status=operations-installed, установлен надзор с запуском при старте Windows и входе пользователя. '
        'Уже работающий сайт не останавливается. Дальнейшее закрытие старого окна приведёт к запуску сайта надзором '
        'после небольшой паузы. Не запускайте вручную второй экземпляр приложения.\r\n'
        'Контроль выполняется раз в 30 секунд: код, Excel-шаблоны, настройки, исходная и активная папки. '
        'Изменения рабочих чатов, БД и вложений не считаются ручной правкой программы. '
        'При расхождении приходят сведения до/после и безопасный текстовый diff. Секреты скрыты. '
        'Файлы самостоятельно не исправляются. Оповещения при сбое обновления и откате используют очередь с повторной отправкой.\r\n'
        'После согласованной перезагрузки запустите CHECK-AFTER-REBOOT.cmd и отправьте operations-reboot-report.json. '
        'Сам установщик ВМ не перезагружает. До этой проверки автозапуск настроен, но реальная перезагрузка ещё не проверена.\r\n'
        'Этот архив и папка operations содержат локальные пути и сведения об установке. Не публикуйте их в публичном GitHub. '
        'Логи и конфиги не присылайте.\r\n'
    ).encode('utf-8-sig')
    meta={'schema':1,'commit':commit,'files':{n:hashlib.sha256(b).hexdigest() for n,b in files.items()}}
    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
        for name,data in files.items():archive.writestr(name,data)
        archive.writestr('operations-kit-manifest.json',json.dumps(meta,indent=2))
    print(json.dumps({'files':len(files)+1,'bytes':output.stat().st_size,'sha256':hashlib.sha256(output.read_bytes()).hexdigest()}))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    for name in ('production-report','rehearsal-kit','recipient','output'):p.add_argument('--'+name,required=True)
    p.add_argument('--release');a=p.parse_args();package(a.production_report,a.rehearsal_kit,a.release,a.recipient,a.output)
