"""Repair supervisor health checks and collect redacted SMTP/background Excel diagnostics."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import smtplib
import socket
import ssl
import subprocess
import time
from uuid import uuid4

from operations_mail import Outbox,settings,redact
from production_watchdog import save,health
from vm_candidate_rehearsal import check_tree


def repair(kit):
    report={'status':'repair-blocked','applicationStopped':False,'productionDataModified':False}
    try:
        manifest=json.loads((kit/'repair-manifest.json').read_text());check_tree(kit,manifest['files'])
        repair_cfg=json.loads((kit/'repair-config.json').read_text())
        root=Path(repair_cfg['root']);ops=root/'operations'
        cfg=json.loads((ops/'config.json').read_text(encoding='utf-8-sig'))
        baseline_path=ops/'integrity-baseline.json';baseline=json.loads(baseline_path.read_text(encoding='utf-8'))
        name='production_watchdog.py';current=ops/name
        old=baseline['supervisor']['files'][name]
        if hashlib.sha256(current.read_bytes()).hexdigest()!=old['sha256']:raise ValueError('Supervisor was manually changed; patch blocked')
        backup=ops/('watchdog-before-'+uuid4().hex+'.bak');shutil.copyfile(current,backup)
        shutil.copyfile(kit/name,current)
        data=current.read_bytes();baseline['supervisor']['files'][name]={'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data),'text':redact(data.decode('utf-8'))}
        save(baseline_path,baseline)
        mail_target=ops/'operations_mail.py'
        if (kit/'operations_mail.py').exists():
            expected=baseline['supervisor']['files']['operations_mail.py']['sha256']
            if hashlib.sha256(mail_target.read_bytes()).hexdigest()!=expected:raise ValueError('Mail module manually changed; patch blocked')
            shutil.copyfile(mail_target,ops/('mail-before-'+uuid4().hex+'.bak'))
            shutil.copyfile(kit/'operations_mail.py',mail_target)
            data=mail_target.read_bytes();baseline['supervisor']['files']['operations_mail.py']={'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data),'text':redact(data.decode('utf-8'))}
            save(baseline_path,baseline)
        check_excel=not repair_cfg.get('skipExcelProbe',False)
        if check_excel:(ops/'excel-diagnostic-report.json').unlink(missing_ok=True)
        if check_excel:save(ops/'diagnostic-request.json',{'requested':True})
        subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(kit/'repair_operations_task.ps1'),'-OperationsDir',str(ops)],check=True,capture_output=True,timeout=30)
        values=settings(cfg['source']);port=int(values.get('SMTP_PORT','587'))
        use_ssl=values.get('SMTP_USE_SSL','false').lower() in ('true','1','yes','on')
        use_tls=values.get('SMTP_USE_TLS','true').lower() in ('true','1','yes','on')
        smtp={'hostConfigured':bool(values.get('SMTP_HOST')),'userConfigured':bool(values.get('SMTP_USER')),
              'passwordConfigured':bool(values.get('SMTP_PASSWORD')),'fromConfigured':bool(values.get('SMTP_FROM') or values.get('SMTP_USER')),
              'port':port,'ssl':use_ssl,'starttls':use_tls}
        report['smtp']=smtp
        if use_ssl and values.get('SMTP_HOST') and (kit/'export_verified_smtp_chain.ps1').exists():
            try:
                chain=subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(kit/'export_verified_smtp_chain.ps1'),'-HostName',values['SMTP_HOST'],'-Port',str(port),'-OutputPath',str(ops/'smtp-verified-ca.pem')],capture_output=True,text=True,encoding='utf-8',timeout=90,check=True)
                smtp['windowsTrust']=json.loads(chain.stdout)
            except Exception as error:smtp['windowsTrust']={'errorType':type(error).__name__}
        ca=str(ops/'smtp-verified-ca.pem') if (ops/'smtp-verified-ca.pem').exists() else None
        try:
            if not values.get('SMTP_HOST'):raise ValueError('SMTP_HOST missing')
            socket.getaddrinfo(values['SMTP_HOST'],port);smtp['dnsResolved']=True
            if not (use_ssl or use_tls):raise ValueError('TLS required')
            cls=smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
            with cls(values['SMTP_HOST'],port,timeout=15,**({'context':ssl.create_default_context(cafile=ca)} if use_ssl else {})) as client:
                smtp['connected']=True
                if not use_ssl:client.starttls(context=ssl.create_default_context(cafile=ca))
                smtp['tlsEstablished']=True
                if values.get('SMTP_USER'):client.login(values['SMTP_USER'],values.get('SMTP_PASSWORD',''))
                smtp['loginSucceeded']=True
        except Exception as error:
            smtp['errorType']=type(error).__name__
            if hasattr(error,'smtp_code'):smtp['responseCode']=error.smtp_code
            if isinstance(error,ssl.SSLCertVerificationError):
                smtp['certificateVerificationFailed']=True
                smtp['verifyCode']=error.verify_code
                smtp['verifyMessage']=error.verify_message
        outbox=Outbox(ops)
        with outbox.db() as db:db.execute('UPDATE events SET next=0 WHERE sent IS NULL')
        report['mail']=outbox.flush(cfg['source'],cfg['recipient'])
        deadline=time.monotonic()+110
        while check_excel and time.monotonic()<deadline and not (ops/'excel-diagnostic-report.json').exists():time.sleep(1)
        if check_excel and (ops/'excel-diagnostic-report.json').exists():report['excel']=json.loads((ops/'excel-diagnostic-report.json').read_text(encoding='utf-8'))
        report['excelAutostartDeferred']=not check_excel
        active=json.loads((root/'active-production.json').read_text())
        report.update(status='health-check-repaired',siteHealthy=health(active.get('frontendCommit',active['activeCommit']),runtime=active['activeRuntime']),autostartConfigured=cfg.get('allowApplicationStart',False))
    except Exception as error:report['errorType']=type(error).__name__
    save(kit/'operations-diagnostic-report.json',report)
    print(report['status']+'. Send operations-diagnostic-report.json. Application was not stopped.')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--kit',type=Path,required=True);a=p.parse_args();repair(a.kit.resolve())
