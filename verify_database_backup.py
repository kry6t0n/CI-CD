"""Read-only PostgreSQL snapshot, restored only into a new loopback cluster.

No services, production restores, application switches or notifications are used.
Raw subprocess output and connection credentials are never included in reports.
"""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
from uuid import uuid4


def command(binary, args, env, timeout=300):
    # A Windows background postgres process can inherit a captured pipe and keep
    # communicate() waiting after pg_ctl exits. Lifecycle output is never needed.
    lifecycle=Path(binary).stem.lower()=='pg_ctl' and '--version' not in args
    result=subprocess.run([str(binary),*map(str,args)],env=env,
                          stdout=subprocess.DEVNULL if lifecycle else subprocess.PIPE,
                          stderr=subprocess.DEVNULL if lifecycle else subprocess.PIPE,timeout=timeout)
    if result.returncode:raise RuntimeError('PostgreSQL command failed: '+Path(binary).stem)
    return result.stdout or b''


def environment():
    return {k:v for k,v in os.environ.items() if k.upper() in
            ('PATH','SYSTEMROOT','WINDIR','TEMP','TMP','APPDATA','LOCALAPPDATA','USERPROFILE')}


def fingerprint(connection):
    """Hash all ordinary/partition leaf table rows without exporting values to reports."""
    from psycopg2 import sql
    tables={}
    with connection.cursor() as cur:
        cur.execute("SELECT n.nspname,c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                    "WHERE c.relkind='r' AND n.nspname NOT LIKE 'pg_%' AND n.nspname<>'information_schema' ORDER BY 1,2")
        names=cur.fetchall()
    for schema,name in names:
        digest=hashlib.sha256();count=0
        with connection.cursor(name='verify_'+uuid4().hex) as cur:
            cur.execute(sql.SQL('SELECT row_to_json(t)::text FROM ONLY {}.{} t ORDER BY row_to_json(t)::text COLLATE "C"')
                        .format(sql.Identifier(schema),sql.Identifier(name)))
            for row in cur:
                encoded=row[0].encode('utf-8');digest.update(len(encoded).to_bytes(8,'big'));digest.update(encoded);count+=1
        tables[schema+'.'+name]={'rows':count,'sha256':digest.hexdigest()}
    with connection.cursor() as cur:
        cur.execute("SELECT table_schema,table_name,column_name,ordinal_position,data_type,is_nullable,column_default "
                    "FROM information_schema.columns WHERE table_schema NOT LIKE 'pg_%' AND table_schema<>'information_schema' "
                    "ORDER BY table_schema,table_name,ordinal_position")
        columns=cur.fetchall()
        cur.execute("SELECT schemaname,tablename,indexname,indexdef FROM pg_indexes WHERE schemaname NOT LIKE 'pg_%' ORDER BY 1,2,3")
        indexes=cur.fetchall()
        cur.execute("SELECT n.nspname,c.relname,k.conname,pg_get_constraintdef(k.oid) FROM pg_constraint k "
                    "JOIN pg_class c ON c.oid=k.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
                    "WHERE n.nspname NOT LIKE 'pg_%' ORDER BY 1,2,3")
        constraints=cur.fetchall()
    structures=hashlib.sha256(json.dumps([columns,indexes,constraints],ensure_ascii=False,default=str).encode()).hexdigest()
    return {'tables':tables,'structure':structures}


def verify_backup(project,root,server,client,connect=None,run=command):
    from dotenv import dotenv_values
    import psycopg2
    connect=connect or psycopg2.connect
    project=Path(project).resolve();root=Path(root).resolve();server=Path(server).resolve();client=Path(client).resolve()
    if os.name!='nt':raise ValueError('Windows fixture required')
    for folder in (root,server,client):
        if not folder.is_dir() or folder.is_symlink() or getattr(folder.lstat(),'st_file_attributes',0)&0x400:
            raise ValueError('Expected real local directories')
    if not (server/'.native-pg-test-only').is_file():raise ValueError('Unmarked test server')
    cfg=dotenv_values(project/'.env_global',encoding='utf-8-sig')
    if cfg.get('DB_PRIMARY_NAME')!='novotent_xslx':raise ValueError('Unexpected database identity')
    credentials={key:cfg['DB_PRIMARY_'+source] for key,source in
                 [('host','HOST'),('dbname','NAME'),('user','USER'),('password','PASSWORD')]}
    credentials['port']=int(cfg.get('DB_PRIMARY_PORT') or 5432)
    env=environment();env.update(PGCLIENTENCODING='UTF8',LC_ALL='C',LANG='C',PGCONNECT_TIMEOUT='5')
    for tool in ('pg_dump','pg_restore','psql'):
        version=run(client/(tool+'.exe'),['--version'],env).decode('utf-8')
        if ' 13.' not in version:raise ValueError('PostgreSQL 13 clients required')
    for tool in ('initdb','pg_ctl','postgres'):
        version=run(server/'bin'/(tool+'.exe'),['--version'],env).decode('utf-8')
        if ' 13.' not in version:raise ValueError('PostgreSQL 13 test server required')
    with closing(connect(**credentials,connect_timeout=5,
                         options='-c default_transaction_read_only=on -c statement_timeout=120000 -c lock_timeout=5000 -c timezone=Europe/Moscow')) as source:
        source.set_session(isolation_level='REPEATABLE READ',readonly=True)
        with source.cursor() as cur:
            cur.execute("SELECT current_setting('server_version_num')::int,current_setting('transaction_read_only'),pg_database_size(current_database())")
            version,readonly,size=cur.fetchone()
            if version//10000!=13 or readonly!='on':raise ValueError('Expected PostgreSQL 13 read-only snapshot')
            if shutil.disk_usage(root).free<max(1024**3,size*6):raise ValueError('Insufficient backup workspace')
            cur.execute('SELECT pg_export_snapshot()');snapshot=cur.fetchone()[0]
        workspace=root/('backup-check-'+uuid4().hex);workspace.mkdir()
        # Backups include business records: restrict access before any data is written.
        identity=run('whoami.exe',['/user','/fo','csv','/nh'],env).decode('ascii',errors='replace')
        match=re.search(r'S-1-\d+(?:-\d+)+',identity)
        if not match:raise ValueError('Unable to identify Windows backup owner')
        run('icacls.exe',[workspace,'/inheritance:r','/grant:r','*'+match.group(0)+':(OI)(CI)F','*S-1-5-18:(OI)(CI)F'],env)
        archive=workspace/'postgres.dump'
        dumpenv={**env,'PGPASSWORD':credentials['password'],'PGOPTIONS':'-c default_transaction_read_only=on -c lock_timeout=5000'}
        common=['-h',credentials['host'],'-p',credentials['port'],'-U',credentials['user'],'--no-password']
        run(client/'pg_dump.exe',[*common,'-d',credentials['dbname'],'-Fc','--snapshot',snapshot,'--file',archive],dumpenv)
        expected=fingerprint(source)
    data=workspace/'restore-cluster';started=False
    password=secrets.token_urlsafe(32);password_file=workspace/'restore-password.tmp'
    password_file.write_text(password,encoding='ascii')
    localenv={**env,'PGPASSWORD':password}
    with socket.socket() as probe:probe.bind(('127.0.0.1',0));port=probe.getsockname()[1]
    try:
        run(server/'bin/initdb.exe',['-D',data,'-U','backup_verifier','-A','scram-sha-256','--pwfile',password_file,'--locale=C','--encoding=UTF8'],env)
        password_file.unlink()
        (data/'pg_hba.conf').write_text('host all all 127.0.0.1/32 scram-sha-256\n',encoding='ascii')
        started=True
        run(server/'bin/pg_ctl.exe',['-D',data,'-l',workspace/'restore-server.log','-o',f'-h 127.0.0.1 -p {port} -F','-w','start'],env)
        local=['-h','127.0.0.1','-p',port,'-U','backup_verifier','--no-password']
        run(client/'psql.exe',[*local,'-d','postgres','-v','ON_ERROR_STOP=1','-c','CREATE DATABASE backup_verify'],localenv)
        run(client/'pg_restore.exe',[*local,'-d','backup_verify','--no-owner','--no-privileges','--exit-on-error',archive],localenv)
        with closing(connect(host='127.0.0.1',port=port,user='backup_verifier',password=password,dbname='backup_verify',connect_timeout=5,
                             options='-c default_transaction_read_only=on -c timezone=Europe/Moscow')) as restored:
            restored.set_session(isolation_level='REPEATABLE READ',readonly=True)
            actual=fingerprint(restored)
        if actual!=expected:raise ValueError('Restored database contents or structure differ')
        result={'schema':1,'status':'backup-restored-and-verified','productionEnabled':False,'databaseModified':False,
                'sourceReadOnly':True,'restoreTarget':'new-loopback-cluster','tablesVerified':len(expected['tables']),
                'dumpBytes':archive.stat().st_size,'dumpSha256':hashlib.sha256(archive.read_bytes()).hexdigest(),
                'rolesAndGrantsRestored':False,'applicationAndChatsBackedUp':False,
                'backupDirectory':str(workspace)}
    finally:
        password_file.unlink(missing_ok=True)
        if started:run(server/'bin/pg_ctl.exe',['-D',data,'-m','fast','-w','stop'],env,timeout=60)
    (workspace/'verification.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    return result


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',type=Path,required=True);args=parser.parse_args()
    report={'status':'backup-verification-failed','productionEnabled':False,'databaseModified':False}
    try:
        manifest=json.loads(args.config.with_name('backup-kit-manifest.json').read_text(encoding='utf-8'))
        base=args.config.parent.resolve()
        for name,digest in manifest['files'].items():
            target=(base/name).resolve()
            if not target.is_relative_to(base) or hashlib.sha256(target.read_bytes()).hexdigest()!=digest:
                raise ValueError('Backup kit integrity failure')
        config=json.loads(args.config.read_text(encoding='utf-8'))
        config['server']=str(base/'postgresql-13-test')
        config['client']=str(base/'postgresql-13-test/bin')
        report=verify_backup(**config)
    except Exception as error:report['errorType']=type(error).__name__
    args.config.with_name('backup-report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(report['status']+'. Send backup-report.json only; do not send the database dump.')
    if report['status']!='backup-restored-and-verified':raise SystemExit(1)


if __name__=='__main__':main()
