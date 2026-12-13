"""Run a copied backend with a fixed loopback-only rehearsal configuration."""
import json
import os
from pathlib import Path
import socket
import sys


def allowed_connection(address,dbport):
    return isinstance(address,tuple) and address[0]=='127.0.0.1' and address[1]==dbport


def validate_database(args,kwargs,dbport):
    forbidden={'dsn','hostaddr','service','servicefile','passfile'}
    if args or forbidden.intersection(kwargs) or kwargs.get('host')!='127.0.0.1' or int(kwargs.get('port',0))!=dbport or kwargs.get('dbname',kwargs.get('database'))!='rehearsal':
        raise OSError('Rehearsal blocks non-test databases')


def internal_socketpair(original_connect,family=None,type=socket.SOCK_STREAM,proto=0):
    # Windows asyncio/xlwings needs a self-pipe implemented with local sockets.
    # Connect only to a listener created here, never an arbitrary loopback port.
    if family not in (None,socket.AF_INET) or type!=socket.SOCK_STREAM:raise OSError('Unsupported internal socket pair')
    listener=socket.socket(socket.AF_INET,type,proto);client=None
    try:
        listener.bind(('127.0.0.1',0));listener.listen(1)
        client=socket.socket(socket.AF_INET,type,proto)
        original_connect(client,listener.getsockname())
        accepted,_=listener.accept()
        return accepted,client
    except Exception:
        if client:client.close()
        raise
    finally:listener.close()


def main():
    cfg=json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    runtime=Path(cfg['runtime']).resolve();work=Path(cfg['workspace']).resolve()
    if not (work/'.vm-rehearsal-only').is_file() or not runtime.is_relative_to(work):raise ValueError('Unmarked runtime')
    if any(runtime.glob('.env*')):raise ValueError('Application dotenv files forbidden')
    host='127.0.0.1';dbport=int(cfg['databasePort']);db='rehearsal'
    if cfg['port'] in (3000,987) or dbport==5432:raise ValueError('Working ports forbidden')
    for prefix in ('DB_PRIMARY','DB_BACKUP'):
        os.environ.update({prefix+'_HOST':host,prefix+'_PORT':str(dbport),prefix+'_NAME':db,
                           prefix+'_USER':'rehearsal',prefix+'_PASSWORD':cfg['databasePassword']})
    os.environ.update(AUTH_SESSION_SECRET=cfg['sessionSecret'],AUTH_REQUIRE_SIGNED_SESSIONS='true',
                      AUTH_PASSWORD_ADMIN=cfg['loginPassword'],SMTP_NOTIFIER_ENABLED='0',HANGAR_CHAT_MAIL_MODE='dry_run',
                      HANGAR_CHAT_ENABLED='1',HANGAR_CHAT_DB=cfg['chat'],FLASK_HOST=host,FLASK_PORT=str(cfg['port']),
                      PRIMARY_HOST=f"http://{host}:{cfg['port']}",BACKUP_HOST=f"http://{host}:{cfg['port']}")
    connect=socket.socket.connect;connect_ex=socket.socket.connect_ex
    def guarded(sock,address):
        if not allowed_connection(address,dbport):raise OSError('Rehearsal blocks external networking')
        return connect(sock,address)
    def guarded_ex(sock,address):
        if not allowed_connection(address,dbport):raise OSError('Rehearsal blocks external networking')
        return connect_ex(sock,address)
    socket.socket.connect=guarded;socket.socket.connect_ex=guarded_ex
    socket.socketpair=lambda family=None,type=socket.SOCK_STREAM,proto=0:internal_socketpair(connect,family,type,proto)
    import psycopg2
    original=psycopg2.connect
    def database(*args,**kwargs):
        validate_database(args,kwargs,dbport)
        return original(**kwargs)
    psycopg2.connect=database
    import smtplib
    def no_mail(*args,**kwargs):raise OSError('Mail disabled in rehearsal')
    smtplib.SMTP=no_mail;smtplib.SMTP_SSL=no_mail
    import xlwings as xw
    from owned_excel import record,existing_excel_pids
    import inspect
    initialize=xw.App.__init__
    signature=inspect.signature(initialize)
    def tracked_excel(self,*args,**kwargs):
        creates_new=signature.bind(self,*args,**kwargs).arguments.get('impl') is None
        existing=existing_excel_pids() if creates_new else set()
        initialize(self,*args,**kwargs)
        if not creates_new:return
        if int(self.pid) in existing:raise ValueError('Refusing to use a pre-existing Excel process')
        try:record(work,int(self.pid))
        except Exception:
            self.quit()
            raise
    xw.App.__init__=tracked_excel
    sys.path.insert(0,str(runtime/'backend'));os.chdir(runtime/'backend')
    import app
    @app.app.after_request
    def mark(response):response.headers['X-Rehearsal-Instance']=cfg['instance'];return response
    app.app.run(host=host,port=cfg['port'],threaded=True,use_reloader=False)


if __name__=='__main__':main()
