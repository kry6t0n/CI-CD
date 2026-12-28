"""Plan reversible file updates and constrained additive PostgreSQL changes."""
import ast
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from uuid import uuid4
import zipfile
from xml.etree import ElementTree as ET

from backup_application_state import digest

SCHEMA = 'backend/schema-additions.json'
USER_SCHEMA = 'backend/user-store-schema.json'
LAUNCHER = 'scripts/start-production-static.js'
REQ = 'backend/requirements.txt'
NODE = {'package.json','package-lock.json'}
# Exact reviewed first release. This does not authorize other modules or DDL.
# gd_quote creates only its own additive gd_quote_jobs table on first use;
# application rollback leaves queued-job history intact.
REVIEWED_NEW_MODULES = {
    'backend/modules/flight_browser.py': '7e1f8435775058b99a466cb5b8507c2571061765cf86796b48b2f802c4cfab71',
    'backend/modules/flight_pilot.py': 'c00b5e33e830d56898519123a5727a98f25bdfbecc75c9330c3ae2aff6be07c2',
    'backend/modules/gd_quote.py': '76d4dcb38cc395a2fad0a3e9a3161d882cfff646c344cb43a8f82774e9895d9c',
    'backend/modules/quote_cover.py': 'dd44b62b96e29b35cbba51df0ba4ce30570de741f65d7eb140f40e1f3dc69057',
}


def user_schema(path):
    """Only new managed-account tables in the existing backed-up SQLite store.

    Changing existing columns is deliberately unsupported: rollback must leave
    old code and existing chat messages usable without restoring live data.
    """
    if not path.exists():return {}
    value=json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(value,dict) or set(value)!={'version','store','tables'} or value['version']!=1 or value['store']!='hangar_chat_sqlite':
        raise ValueError('Unsupported account store declaration')
    tables=value['tables']
    if not isinstance(tables,dict) or not tables:raise ValueError('Expected account tables')
    for table,columns in tables.items():
        if not re.fullmatch(r'managed_[a-z_]{1,50}',table) or not isinstance(columns,dict) or not columns:
            raise ValueError('Invalid account table')
        if list(columns.values()).count('TEXT PRIMARY KEY')!=1:raise ValueError('Account table requires one primary key')
        for name,kind in columns.items():
            if not re.fullmatch(r'[a-z_]{1,63}',name) or kind not in ('TEXT','INTEGER','REAL','TEXT PRIMARY KEY'):
                raise ValueError('Invalid account column')
    return tables


def additions(path):
    if not path.exists():
        return []
    rows = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(rows,list):
        raise ValueError('Expected column list')
    seen=set()
    for row in rows:
        if not isinstance(row,dict) or set(row)!={'table','column','type'}:
            raise ValueError('Only additive columns supported')
        pair=(row['table'],row['column'])
        if any(not re.fullmatch('[a-z][a-z0-9_]{0,62}',v) for v in pair) or pair in seen:
            raise ValueError('Invalid column identity')
        if row['type'] not in ('integer','text','boolean','numeric','bigint','date'):
            raise ValueError('Unsupported type')
        seen.add(pair)
    return rows


def migrate(credentials,rows):
    from contextlib import closing
    import psycopg2
    from psycopg2 import sql
    with closing(psycopg2.connect(**credentials,connect_timeout=5,
            options='-c lock_timeout=3000 -c statement_timeout=15000')) as db:
        with db, db.cursor() as cur:
            for row in rows:
                t,c,k=row['table'],row['column'],row['type']
                cur.execute("SELECT data_type,is_nullable,column_default FROM information_schema.columns WHERE table_schema='public' AND table_name=%s AND column_name=%s",(t,c))
                existing=cur.fetchone()
                if existing:
                    if existing!=(k,'YES',None):
                        raise ValueError('Column conflicts with planned type')
                    continue
                cur.execute(sql.SQL("ALTER TABLE ONLY public.{} ADD COLUMN {} {}").format(
                    sql.Identifier(t),sql.Identifier(c),sql.SQL(k)))


def workbook(path):
    with zipfile.ZipFile(path) as book:
        if book.testzip() or any(n.lower().endswith('vbaproject.bin') for n in book.namelist()):
            raise ValueError('Invalid workbook or VBA')
        tree=ET.fromstring(book.read('xl/workbook.xml'))
        sheets=[s.attrib['name'] for s in tree.findall('.//{*}sheet')]
        if not sheets:
            raise ValueError('Empty workbook')
        for n in book.namelist():
            if n.startswith('xl/worksheets/') and n.endswith('.xml'):
                for f in ET.fromstring(book.read(n)).iterfind('.//{*}f'):
                    if '#REF!' in (f.text or ''):
                        raise ValueError('Broken formula reference')
        return sheets


def ddl(path):
    tree=ast.parse(path.read_bytes())
    compile(tree,str(path),'exec')
    return sorted(n.value for n in ast.walk(tree) if isinstance(n,ast.Constant)
                  and isinstance(n.value,str) and re.search(r'(?i)\b(create|drop|alter|truncate|rename)\s+(table|column|schema|index|view|type|database|sequence)\b',n.value))


def plan(runtime,app,files):
    changes=[]
    accounts=None
    if USER_SCHEMA in files:
        previous=user_schema(runtime/USER_SCHEMA)
        accounts=user_schema(app/USER_SCHEMA)
        if any(accounts.get(table)!=columns for table,columns in previous.items()):
            raise ValueError('Account schema history changed')
    for name,h in files.items():
        if name.startswith('build/'):
            continue
        old,new=runtime/name,app/name
        if not old.resolve().is_relative_to(runtime.resolve()) or old.resolve()!=old.absolute():
            raise ValueError('Unexpected deployment path')
        if old.exists() and digest(old)==h:
            continue
        if digest(new)!=h:
            raise ValueError('Changed candidate')
        if name==USER_SCHEMA:
            if not accounts:raise ValueError('Empty account schema')
        elif name==SCHEMA:
            prev=additions(old)
            if additions(new)[:len(prev)]!=prev:
                raise ValueError('Migration history changed')
        elif not old.is_file():
            if REVIEWED_NEW_MODULES.get(name) != h:
                raise ValueError('New file needs review')
            ddl(new)  # Parse and compile even an explicitly reviewed module.
        elif re.fullmatch(r'backend/(?:modules/)?[^/]+\.py',name):
            if ddl(old)!=ddl(new):
                # Reviewed generic CREATE engine for the declarative SQLite
                # account store; any other DDL change is still blocked.
                allowed='CREATE TABLE IF NOT EXISTS "'
                before,after=ddl(old),ddl(new)
                if not (accounts and name=='backend/modules/auth_tokens.py' and
                        after==sorted(before+[allowed])):
                    raise ValueError('Use schema-additions for DDL')
        elif re.fullmatch(r'backend/(?:modules/)?[^/]+\.xlsx',name):
            if workbook(old)!=workbook(new):
                raise ValueError('Workbook sheet contract changed')
        elif name not in NODE|{REQ}:
            raise ValueError('Unsupported runtime change')
        changes.append(name)
    return changes


def prepare_dependencies(cfg,app,runtime,work,changes):
    python=cfg['python']
    launcher=(runtime/LAUNCHER).read_text(encoding='utf-8')
    def run(args):
        subprocess.run(args,cwd=work,capture_output=True,check=True,timeout=420)
    if REQ in changes:
        for line in (app/REQ).read_text().splitlines():
            if line.strip() and not line.startswith('#') and not re.fullmatch(r'[A-Za-z0-9][\w.-]*[\d.,<>=!~]*(?:; sys_platform == .win32.)?',line):
                raise ValueError('Only named Python packages supported')
        run([python,'-m','venv',str(work/'venv')])
        python=str(work/'venv/Scripts/python.exe')
        pip=[cfg['python'],'-m','pip','--python',python]
        run([*pip,'install','--only-binary=:all:','--disable-pip-version-check','-r',str(app/REQ)])
        run([*pip,'check'])
        run([python,'-c','import flask,flask_cors,dotenv,psycopg2,requests,xlwings,openpyxl,reportlab'])
        launcher,count=re.subn(r'^const python = .*?;$',lambda _: 'const python = '+json.dumps(python)+';',launcher,flags=re.M)
        if count!=1:raise ValueError('Unknown Python launcher')
    if NODE.intersection(changes):
        for name in NODE:shutil.copyfile(app/name,work/name)
        cli=Path(cfg['node']).parent/'node_modules/npm/bin/npm-cli.js'
        run([cfg['node'],str(cli),'ci','--ignore-scripts','--no-audit','--no-fund'])
        dotenv=json.dumps(str(work/'node_modules/dotenv'))
        run([cfg['node'],'-e','require('+dotenv+').parse("A=1")'])
        launcher,count=re.subn(r'^const dotenv = require\(.*?\);$',lambda _: 'const dotenv = require('+dotenv+');',launcher,flags=re.M)
        if count!=1:raise ValueError('Unknown Node launcher')
    if (NODE|{REQ}).intersection(changes):
        path=work/'launcher.js'
        path.write_text(launcher,encoding='utf-8')
        run([cfg['node'],'--check',str(path)])
        changes.append(LAUNCHER)
    return python


def snapshot(runtime,work,changes):
    hashes={}
    for name in changes:
        path=runtime/name
        hashes[name]=digest(path) if path.exists() else None
        if hashes[name]:
            copy=work/'before'/name
            copy.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(path,copy)
            if digest(copy)!=hashes[name]:raise ValueError('Invalid backup')
    (work/'file-hashes.json').write_text(json.dumps(hashes))
    return hashes


def replace(path,source,expected):
    tmp=path.with_name('.swap-'+uuid4().hex)
    try:
        shutil.copyfile(source,tmp)
        if digest(tmp)!=expected:raise ValueError('File hash mismatch')
        os.replace(tmp,path)
        if path.suffix=='.py':
            for cached in (path.parent/'__pycache__').glob(path.stem+'.*.pyc'):
                cached.unlink(missing_ok=True)
    finally:
        tmp.unlink(missing_ok=True)


def restore(runtime,work,hashes):
    for name,h in hashes.items():
        path=runtime/name
        if h is None:
            if name not in (SCHEMA,USER_SCHEMA) and name not in REVIEWED_NEW_MODULES:raise ValueError('Unexpected new file')
            path.unlink(missing_ok=True)
        elif not path.exists() or digest(path)!=h:
            replace(path,work/'before'/name,h)
