"""Windows production supervisor with immutable file baselines and durable alerts."""
import argparse
import hashlib
import hmac
from datetime import datetime,timezone,timedelta
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time
from uuid import uuid4

from operations_mail import Outbox,settings,alert_from_report
from operations_integrity import inventory,control_inventory,compare,signature
from vm_candidate_rehearsal import call
from production_bootstrap import terminate_owned


def save(path,value):
    temp=path.with_suffix('.tmp-'+uuid4().hex)
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(temp,path)


def now():return datetime.now(timezone(timedelta(hours=3))).isoformat(timespec='seconds')


def seed_workbook(path):
    import zipfile
    files={
      '[Content_Types].xml':'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
      '_rels/.rels':'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
      'xl/workbook.xml':'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Probe" sheetId="1" r:id="rId1"/></sheets></workbook>',
      'xl/_rels/workbook.xml.rels':'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
      'xl/worksheets/sheet1.xml':'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1"><f>17*19</f><v>323</v></c></row></sheetData></worksheet>'}
    with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as archive:
        for name,data in files.items():archive.writestr(name,data)


def probe_excel(folder):
    import xlwings as xw
    from owned_excel import existing_excel_pids,record,cleanup
    folder=Path(folder).resolve();folder.mkdir(parents=True,exist_ok=True)
    before=existing_excel_pids();app=None;book=None;pid=None
    result={'status':'excel-background-probe-failed','timeMoscow':now()}
    try:
        app=xw.App(visible=False,add_book=False)
        if app.pid in before:raise ValueError('Refusing an existing Excel instance')
        pid=app.pid
        record(folder,app.pid);app.display_alerts=False;app.screen_updating=False
        book=app.books.add();book.sheets[0].range('A1').formula='=17*19';app.calculate()
        if book.sheets[0].range('A1').value!=323:raise ValueError('Excel formula mismatch')
        import tempfile
        locations=[('operations',folder),('profile-temp',Path(tempfile.mkdtemp(prefix='novotent-excel-probe-')))]
        result['saveTests']=[];saved=False
        for label,directory in locations:
            entry={'location':label}
            try:
                target=directory/'probe.xlsx'
                marker=directory/'python-write-test.txt';marker.write_text('synthetic');marker.unlink()
                entry['pythonWriteSucceeded']=True
                book.api.SaveAs(str(target),51)
                book.close();book=app.books.open(str(target))
                if book.sheets[0].range('A1').value!=323:raise ValueError('Excel reopen mismatch')
                entry['status']='save-and-reopen-passed';saved=True
            except Exception as error:
                entry['status']='save-failed';entry['errorType']=type(error).__name__
                info=getattr(error,'excepinfo',None)
                if info:entry['description']=str(info[2] or '')[:1200]
                if info and isinstance(info[5],int):entry['scode']=hex(info[5]&0xffffffff)
                if hasattr(error,'hresult'):entry['hresult']=hex(error.hresult&0xffffffff)
            result['saveTests'].append(entry)
            if saved:break
        if not saved:
            entry={'location':'existing-template-copy','method':'Save'}
            try:
                book.close();book=None
                target=folder/'existing-template-probe.xlsx';seed_workbook(target)
                book=app.books.open(str(target));book.sheets[0].range('A1').formula='=23*19';app.calculate()
                if book.sheets[0].range('A1').value!=437:raise ValueError('Existing workbook calculation mismatch')
                book.api.Save();book.close();book=app.books.open(str(target))
                if book.sheets[0].range('A1').value!=437:raise ValueError('Saved result mismatch')
                entry['status']='save-and-reopen-passed';saved=True
            except Exception as error:
                entry['status']='save-failed';entry['errorType']=type(error).__name__
                info=getattr(error,'excepinfo',None)
                if info:entry['description']=str(info[2] or '')[:1200]
            result['saveTests'].append(entry)
        if not saved:raise ValueError('Neither SaveAs nor Save of a prepared workbook passed')
        result.update(status='excel-background-probe-passed',excelVersion=str(app.version))
    except Exception as error:
        result['errorType']=type(error).__name__
        if hasattr(error,'hresult'):result['hresult']=hex(error.hresult & 0xffffffff)
        info=getattr(error,'excepinfo',None)
        if info:
            result['comSource']=str(info[1] or '')[:200]
            result['comDescription']=str(info[2] or '')[:1200]
    finally:
        if pid and pid not in before:
            try:
                if book:book.close()
                book=None
                app.quit();app=None
                import gc
                gc.collect()
                deadline=time.monotonic()+10
                while pid in existing_excel_pids() and time.monotonic()<deadline:time.sleep(.25)
            except Exception:pass
        try:cleanup(folder)
        except Exception as error:result.update(status='excel-background-probe-failed',cleanupErrorType=type(error).__name__)
        save(folder/'excel-probe-report.json',result)
    return result['status']=='excel-background-probe-passed'


def ports_busy():
    for port in (3000,987):
        with socket.socket() as s:
            s.settimeout(1)
            if s.connect_ex(('127.0.0.1',port))==0:return True
    return False


def health(commit,startup=False,runtime=None):
    try:
        status,value,_=call(3000,'/__release',timeout=4)
        if status!=200 or not isinstance(value,dict) or value.get('commit')!=commit:return False
        if runtime:
            # New account management must not make monitoring depend on a
            # person's password. Older releases retain their existing check.
            source=Path(runtime)/'backend/app.py'
            if source.is_file() and 'def operations_health(' in source.read_text(encoding='utf-8'):
                secret=settings(runtime).get('AUTH_SESSION_SECRET','')
                if not secret:
                    # The stock Windows launcher persists a generated key here
                    # when no explicit key is configured in environment files.
                    secret=(Path(runtime)/'.calc-audit/windows-session-secret').read_text(encoding='utf-8').strip()
                if len(secret.encode('utf-8'))<32:return False
                proof='ops-health-v1.'+str(int(time.time()))+'.'+uuid4().hex
                proof+='.'+hmac.new(secret.encode('utf-8'),proof.encode('ascii'),hashlib.sha256).hexdigest()
                # The existing startup gate already permits this read-only
                # route. No live change to its entry-point script is needed.
                status,body,_=call(3000,'/__backend/api/hangar-chat/rooms?operations_health=1',token=proof,timeout=5)
                return status==200 and isinstance(body,dict) and body.get('status')=='healthy'
            password=json.loads((Path(runtime)/'deploy-cicd/health-auth.json').read_text())['password']
            status,auth,_=call(3000,'/__backend/auth/login',{'username':'admin','password':password},timeout=5)
            if status!=200 or not isinstance(auth,dict) or not auth.get('success'):return False
            if startup:return True
            token=auth.get('user',{}).get('access_token')
            return bool(token) and call(3000,'/__backend/api/hangar-chat/rooms',token=token,timeout=5)[0]==200
        return call(987,'/healthz',timeout=4)[0]==200
    except (OSError,ValueError,KeyError):return False


class Supervisor:
    def __init__(self,cfg):
        self.cfg=cfg;self.root=Path(cfg['root']);self.ops=self.root/'operations'
        self.outbox=Outbox(self.ops);self.process=None;self.unhealthy_since=None;self.next_start=0
        self.state_path=self.ops/'watch-state.json'
        self.state=json.loads(self.state_path.read_text()) if self.state_path.exists() else {'drift':{},'reports':{}}
        self.baselines=json.loads((self.ops/'integrity-baseline.json').read_text(encoding='utf-8'))

    def event(self,kind,identity,details):
        body='Время по Москве: '+now()+'\nПроект: авторасчётка\n'+str(details)
        return self.outbox.enqueue(kind,identity,body)

    def drift(self):
        self.baselines=json.loads((self.ops/'integrity-baseline.json').read_text(encoding='utf-8'))
        values=settings(self.cfg['source'])
        secrets=[v for k,v in values.items() if any(s in k for s in ('PASSWORD','SECRET','TOKEN','KEY'))]
        clean=True
        for label,baseline in self.baselines.items():
            after=(control_inventory if baseline.get('control') else inventory)(baseline['root'],secrets)
            changes=compare(baseline['files'],after)
            sig=signature(changes) if changes else ''
            prior=self.state['drift'].get(label,'')
            if sig:
                clean=False
                if prior!=sig:
                    sequence=self.state.get('driftSequence',0)+1;self.state['driftSequence']=sequence
                    self.event('file-drift',label+'|'+sig+'|'+str(sequence),
                        'Папка: '+label+'\nУстановленная версия: '+baseline.get('commit','исходная папка')+
                        '\nАвтоматическое исправление файлов не выполнялось. До/после и изменения:\n'+json.dumps(changes,ensure_ascii=False,indent=2))
            elif prior:self.event('file-restored',label+'|'+prior,'Папка: '+label+'\nФайлы снова совпадают с проверенной копией.')
            self.state['drift'][label]=sig
        return clean

    def reports(self):
        for name in self.cfg.get('reports',[]):
            p=Path(name)
            if not p.is_file():continue
            try:value=json.loads(p.read_text(encoding='utf-8-sig'))
            except (OSError,ValueError):continue
            if value.get('status') not in ('production-update-blocked','production-rolled-back'):continue
            fingerprint=signature(value)
            if self.state['reports'].get(name)==fingerprint:continue
            alert_from_report(self.root,value,name+'|'+value.get('attemptId',fingerprint))
            self.state['reports'][name]=fingerprint

    def maintenance(self):
        p=self.ops/'maintenance.json'
        if not p.exists():return False
        try:return float(json.loads(p.read_text())['expires'])>time.time()
        except (ValueError,KeyError,OSError):return False

    def start(self,active):
        if not self.cfg.get('allowApplicationStart',False):
            self.event('startup-failed','excel-preflight-'+str(int(time.time()//3600)),
                       'Мониторинг и почтовые оповещения работают. Автозапуск расчётки заблокирован: Excel не прошёл проверку в фоновом задании Windows. Текущие процессы не завершались.');return
        runtime=Path(active['activeRuntime']);expected=Path(active['workspace'])
        if runtime.parent!=expected or expected.parent!=self.root or runtime.name not in ('candidate','previous') or not (expected/'.production-bootstrap-only').is_file():
            raise ValueError('Unrecognized active runtime')
        if str(runtime) not in {v['root'] for v in self.baselines.values()}:raise ValueError('Runtime has no approved baseline')
        # Never execute a manually modified launcher, template or configuration after reboot.
        if compare(next(v['files'] for v in self.baselines.values() if v['root']==str(runtime)),inventory(runtime)):
            self.event('startup-failed','drift-'+signature(active),'Запуск остановлен: файлы отличаются от проверенной версии. Работающие процессы не завершались.');return
        probe=self.ops/('excel-startup-'+uuid4().hex)
        try:
            check=subprocess.run([self.cfg['python'],str(self.ops/'production_watchdog.py'),'--probe-excel',str(probe)],
                                 timeout=90,capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        finally:
            from owned_excel import cleanup
            cleanup(probe)
        if check.returncode:
            self.event('startup-failed','excel-'+str(int(time.time()//3600)),'Excel не прошёл фоновый тест; рабочая база не изменялась. См. локальный excel-probe-report.json.');return
        ready=runtime/'deploy-cicd/ready';ready.unlink(missing_ok=True)
        log=(self.ops/'application-supervised.log').open('ab')
        self.process=subprocess.Popen([self.cfg['node'],str(runtime/'scripts/start-production-static.js')],cwd=runtime,
                                      stdout=log,stderr=log,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0));log.close()
        deadline=time.monotonic()+90
        while time.monotonic()<deadline and self.process.poll() is None:
            if health(active.get('frontendCommit',active['activeCommit']),startup=True,runtime=runtime):
                ready.write_text('supervisor health checks passed');return
            time.sleep(1)
        terminate_owned(self.process);self.process=None
        self.event('startup-failed','start-'+str(int(time.time()//3600)),
                   'Не удалось запустить установленную версию '+active['activeCommit']+'. До запуска порты были свободны. БД не восстанавливалась; повторная попытка через минуту.')

    def tick(self):
        path=self.ops/'config.json'
        if path.exists():self.cfg=json.loads(path.read_text(encoding='utf-8-sig'))
        active=json.loads((self.root/'active-production.json').read_text(encoding='utf-8'))
        if self.maintenance():return
        if (self.ops/'delivery-config.json').exists():
            from github_delivery import poll
            try:poll(self.root)
            except Exception as error:
                save(self.ops/'delivery-error.json',{'timeMoscow':now(),'errorType':type(error).__name__})
                self.event('update-failed','dispatch-'+str(int(time.time()//3600)),
                           'Не удалось проверить запросы GitHub. Контроль сайта продолжается. '+type(error).__name__)
            if self.maintenance():return
            active=json.loads((self.root/'active-production.json').read_text(encoding='utf-8'))
        request=self.ops/'diagnostic-request.json'
        if request.exists():
            request.unlink()
            folder=self.ops/('excel-diagnostic-'+uuid4().hex)
            try:
                subprocess.run([self.cfg['python'],str(self.ops/'production_watchdog.py'),'--probe-excel',str(folder)],timeout=90,capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                diagnostic=json.loads((folder/'excel-probe-report.json').read_text(encoding='utf-8'))
            except Exception as error:diagnostic={'status':'probe-incomplete','errorType':type(error).__name__}
            finally:
                from owned_excel import cleanup
                cleanup(folder)
            save(self.ops/'excel-diagnostic-report.json',diagnostic)
        clean=self.drift();self.reports()
        if time.time() >= self.state.get('nextRetention', 0):
            try:
                from operations_retention import cleanup
                result = cleanup(self.root, dry_run=True)
                result['policy'] = 'Automatic backup deletion disabled; report only. All backups and rollback versions preserved.'
                save(self.ops/'retention-report.json', result)
                self.state['nextRetention'] = time.time() + (300 if result['status']=='retention-deferred' else 21600)
            except Exception as error:
                self.state['nextRetention'] = time.time()+3600
                self.event('update-failed','retention-'+str(int(time.time()//86400)),
                           'Не удалось проверить старые резервные копии. Копии сохранены. Ошибка: '+type(error).__name__)
        if not self.maintenance():
            if health(active.get('frontendCommit',active['activeCommit']),runtime=active['activeRuntime']):self.unhealthy_since=None
            else:
                if self.unhealthy_since is None:self.unhealthy_since=time.monotonic()
                elapsed=time.monotonic()-self.unhealthy_since
                if elapsed>=30 and time.time()>=self.next_start:
                    self.next_start=time.time()+60
                    if not ports_busy():self.start(active)
                    elif elapsed>=90:self.event('service-down','busy-'+str(int(time.time()//3600)),
                        'Сайт или backend не отвечает ожидаемой версией. Порты заняты; чужие и текущие процессы автоматически не завершаются.')
        mail=self.outbox.flush(self.cfg['source'],self.cfg['recipient'])
        save(self.state_path,self.state)
        save(self.ops/'operations-status.json',{'timeMoscow':now(),'status':'monitoring','siteHealthy':health(active.get('frontendCommit',active['activeCommit']),runtime=active['activeRuntime']),
             'integrityClean':clean,'activeCommit':active['activeCommit'],'mail':mail,'processId':os.getpid()})


def main():
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path);p.add_argument('--probe-excel',type=Path);p.add_argument('--cleanup-probe',type=Path);args=p.parse_args()
    if args.cleanup_probe:
        folder=args.cleanup_probe.resolve()
        if folder.parent!=Path(__file__).resolve().parent or not folder.name.startswith('NovotentExcelProbe-'):raise ValueError('Unexpected probe folder')
        from owned_excel import cleanup
        cleanup(folder);return
    if args.probe_excel:raise SystemExit(0 if probe_excel(args.probe_excel) else 1)
    cfg=json.loads(args.config.read_text(encoding='utf-8-sig'));ops=args.config.parent
    import msvcrt
    lock=(ops/'supervisor.lock').open('a+b');lock.seek(0);lock.write(b'1');lock.flush();lock.seek(0)
    try:msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
    except OSError:return
    monitor=Supervisor(cfg)
    while True:
        try:monitor.tick()
        except Exception as error:
            save(ops/'operations-error.json',{'timeMoscow':now(),'errorType':type(error).__name__})
            monitor.event('startup-failed','monitor-'+type(error).__name__+'-'+str(int(time.time()//3600)),
                          'Ошибка контроля: '+type(error).__name__+'. Содержимое настроек и пароли скрыты.')
            monitor.outbox.flush(cfg['source'],cfg['recipient'])
        time.sleep(30)


if __name__=='__main__':main()
