"""Private durable alert outbox; SMTP credentials stay in the existing VM env files."""
from datetime import datetime,timezone,timedelta
from contextlib import contextmanager
from email.message import EmailMessage
from email.utils import format_datetime
import hashlib
import json
from pathlib import Path
import re
import smtplib
import sqlite3
import ssl
import time

TITLES={
    'update-failed':'Не удалось обновить авторасчётку',
    'rollback':'Выполнен откат авторасчётки',
    'file-drift':'Вручную изменены файлы авторасчётки',
    'file-restored':'Файлы авторасчётки возвращены к проверенной версии',
    'startup-failed':'Не удалось запустить авторасчётку',
    'service-down':'Авторасчётка не отвечает',
    'mail-test':'Проверка уведомлений авторасчётки',
}


def settings(project):
    from dotenv import dotenv_values
    values={}
    for name in ('.env_global','.env'):
        values.update({k:v for k,v in dotenv_values(Path(project)/name,encoding='utf-8-sig',interpolate=False).items() if v is not None})
    return values


def redact(text,values=()):
    text=str(text)
    for value in sorted(set(v for v in values if isinstance(v,str) and len(v)>=4),key=len,reverse=True):
        text=text.replace(value,'[СКРЫТО]')
    text=re.sub(r'(?im)^.*(?:password|passwd|secret|token|credential|api[_-]?key|authorization|private.key).*$', '[СТРОКА С СЕКРЕТОМ СКРЫТА]',text)
    text=re.sub(r'(?i)(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?)://[^\s]+','[ПОДКЛЮЧЕНИЕ СКРЫТО]',text)
    text=re.sub(r'(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}','[ТОКЕН СКРЫТ]',text)
    return text


class Outbox:
    def __init__(self,folder):
        self.folder=Path(folder);self.folder.mkdir(parents=True,exist_ok=True)
        self.path=self.folder/'alerts.sqlite3'
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY,kind TEXT,body TEXT,created REAL,sent REAL,attempts INTEGER DEFAULT 0,next REAL DEFAULT 0,error TEXT)')

    @contextmanager
    def db(self):
        db=sqlite3.connect(self.path,timeout=15)
        db.execute('PRAGMA busy_timeout=15000')
        try:
            with db:yield db
        finally:db.close()

    def enqueue(self,kind,identity,body):
        if kind not in TITLES:raise ValueError('Unknown alert kind')
        identifier=hashlib.sha256((kind+'|'+identity).encode()).hexdigest()
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO events(id,kind,body,created) VALUES(?,?,?,?)',(identifier,kind,str(body),time.time()))
        return identifier

    def flush(self,project,recipient,limit=10):
        config=settings(project);result={'sent':0,'pending':0,'failed':0}
        if (self.folder/'smtp-verified-ca.pem').exists():config['DEPLOY_ALERTS_CA_FILE']=str(self.folder/'smtp-verified-ca.pem')
        with self.db() as db:
            rows=db.execute('SELECT id,kind,body,created,attempts FROM events WHERE sent IS NULL AND next<=? ORDER BY created LIMIT ?',(time.time(),limit)).fetchall()
        for identifier,kind,body,created,attempts in rows:
            try:
                deliver(config,recipient,identifier,kind,body,created)
                with self.db() as db:db.execute('UPDATE events SET sent=?,error=NULL WHERE id=?',(time.time(),identifier))
                result['sent']+=1
            except Exception as error:
                with self.db() as db:
                    db.execute('UPDATE events SET attempts=attempts+1,next=?,error=? WHERE id=?',
                               (time.time()+min(3600,30*2**min(attempts,7)),type(error).__name__,identifier))
                result['failed']+=1
        with self.db() as db:result['pending']=db.execute('SELECT count(*) FROM events WHERE sent IS NULL').fetchone()[0]
        return result


def deliver(config,recipient,identifier,kind,body,created):
    host=config.get('SMTP_HOST','');sender=config.get('SMTP_FROM') or config.get('SMTP_USER')
    use_ssl=config.get('SMTP_USE_SSL','false').lower() in ('true','1','yes','on')
    use_tls=config.get('SMTP_USE_TLS','true').lower() in ('true','1','yes','on')
    if not host or not sender:raise ValueError('SMTP settings missing')
    if not (use_ssl or use_tls):raise ValueError('TLS required for developer alerts')
    secrets=[v for k,v in config.items() if any(s in k.upper() for s in ('PASSWORD','TOKEN','SECRET','KEY'))]
    message=EmailMessage();message['Subject']=TITLES[kind];message['From']=sender;message['To']=recipient
    message['Date']=format_datetime(datetime.fromtimestamp(created,timezone(timedelta(hours=3))))
    message['Message-ID']='<'+identifier+'@deployment-alert.local>'
    sanitized=redact(body,secrets)
    message.set_content(sanitized[:128000]+ ('\n[ПИСЬМО СОКРАЩЕНО; ПОЛНЫЙ ОТЧЁТ ХРАНИТСЯ В ЛОКАЛЬНОЙ ОЧЕРЕДИ]' if len(sanitized)>128000 else ''))
    context=ssl.create_default_context(cafile=config.get('DEPLOY_ALERTS_CA_FILE'));port=int(config.get('SMTP_PORT','465' if use_ssl else '587'))
    cls=smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
    kwargs={'context':context} if use_ssl else {}
    with cls(host,port,timeout=20,**kwargs) as smtp:
        if not use_ssl:smtp.starttls(context=context)
        if config.get('SMTP_USER'):smtp.login(config['SMTP_USER'],config.get('SMTP_PASSWORD',''))
        refused=smtp.send_message(message)
        if refused:raise RuntimeError('SMTP recipient refused')


def alert_from_report(root,report,identity):
    """Called by future installers; never lets notification errors interrupt rollback."""
    try:return _alert_from_report(root,report,identity)
    except Exception:return False


def _alert_from_report(root,report,identity):
    config_path=Path(root)/'operations/config.json'
    if not config_path.is_file():return
    cfg=json.loads(config_path.read_text(encoding='utf-8-sig'))
    status=report.get('status','')
    kinds=['update-failed','rollback'] if status=='production-rolled-back' else ['update-failed']
    safe={k:report[k] for k in ('status','phase','activeCommit','previousCommit','candidateCommit','errorType','reason','freshDatabaseBackup','freshStateBackup','productionDataRestored') if k in report}
    values=settings(cfg['source']) if cfg.get('source') else {}
    secrets=[v for k,v in values.items() if any(s in k for s in ('PASSWORD','TOKEN','SECRET','KEY'))]
    for kind in kinds:
        Outbox(config_path.parent).enqueue(kind,identity,redact(json.dumps(safe,ensure_ascii=False,indent=2),secrets))
