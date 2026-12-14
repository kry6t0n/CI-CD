"""Opt-in real Windows PostgreSQL 13 roundtrip on synthetic data only."""
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch
import subprocess

from verify_database_backup import command,environment,verify_backup,NativeCommandError,failure_reason,prepare_native_server
from probe_native_init import safe_output


class SafeFailureTests(unittest.TestCase):
    def test_native_server_is_copied_from_unicode_package_and_cache_tampering_is_rejected(self):
        import hashlib
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve();base=root/'package-\u0410\u0434\u043c\u0438\u043d';base.mkdir()
            files={'bin/initdb.exe':b'init-test','bin/postgres.exe':b'postgres-test','.native-pg-test-only':b'test'}
            for name,data in files.items():
                path=base/'postgresql-13-test'/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data)
            manifest={'files':{'postgresql-13-test/'+n:hashlib.sha256(v).hexdigest() for n,v in files.items()}}
            target=prepare_native_server(base,root,manifest)
            self.assertTrue(str(target).isascii())
            self.assertEqual(prepare_native_server(base,root,manifest),target)
            (target/'bin/initdb.exe').write_bytes(b'modified')
            with self.assertRaises(ValueError):prepare_native_server(base,root,manifest)

    def test_init_diagnostics_remove_user_paths_and_password(self):
        raw=b'initdb: error: could not open "C:\\private folder\\file" with synthetic-secret'
        text=safe_output(raw,secret='synthetic-secret')
        self.assertIn('could not open',text)
        self.assertNotIn('private folder',text)
        self.assertNotIn('synthetic-secret',text)

    def test_native_error_exports_category_and_code_without_raw_credentials(self):
        result=subprocess.CompletedProcess([],1,b'',b'password authentication failed for user secret-user secret-password')
        with patch('verify_database_backup.subprocess.run',return_value=result):
            with self.assertRaises(NativeCommandError) as caught:command('pg_dump.exe',[],{})
        self.assertEqual(caught.exception.reason,'authentication-failed')
        self.assertEqual(caught.exception.code,1)
        self.assertNotIn('secret',str(caught.exception))

    def test_missing_windows_runtime_exit_code(self):
        self.assertEqual(failure_reason(b'',3221225781),'missing-runtime-or-dll')


@unittest.skipUnless(os.environ.get('BACKUP_NATIVE_TEST_SERVER'), 'opt-in native fixture required')
class NativeBackupTests(unittest.TestCase):
    def test_snapshot_restore_rows_columns_indexes_and_constraints(self):
        server=Path(os.environ['BACKUP_NATIVE_TEST_SERVER']).resolve()
        client=server/'bin';env=environment()
        with tempfile.TemporaryDirectory(prefix='backup-synthetic-') as folder:
            root=Path(folder);data=root/'source';started=False
            with socket.socket() as probe:probe.bind(('127.0.0.1',0));port=probe.getsockname()[1]
            try:
                command(server/'bin/initdb.exe',['-D',data,'-U','synthetic','-A','trust','--locale=C','--encoding=UTF8'],env)
                started=True
                command(server/'bin/pg_ctl.exe',['-D',data,'-l',root/'source.log','-o',f'-h 127.0.0.1 -p {port} -F','-w','start'],env)
                common=['-h','127.0.0.1','-p',port,'-U','synthetic','--no-password']
                command(client/'psql.exe',[*common,'-d','postgres','-v','ON_ERROR_STOP=1','-c','CREATE DATABASE novotent_xslx'],env)
                command(client/'psql.exe',[*common,'-d','novotent_xslx','-v','ON_ERROR_STOP=1','-c',
                    "CREATE TABLE example(id serial PRIMARY KEY,note text NOT NULL, value numeric CHECK(value>0)); "
                    "INSERT INTO example(note,value) VALUES ('synthetic-one',1.5),('synthetic-two',2); CREATE INDEX note_idx ON example(note);"],env)
                (root/'.env_global').write_text(f'DB_PRIMARY_HOST=127.0.0.1\nDB_PRIMARY_PORT={port}\nDB_PRIMARY_NAME=novotent_xslx\nDB_PRIMARY_USER=synthetic\nDB_PRIMARY_PASSWORD=synthetic-only\n',encoding='utf-8')
                from application_rollout import migrate
                columns=[dict(table='example',column='category',type='text')]
                result=verify_backup(root,root,server,client,columns=columns)
                credentials=dict(host='127.0.0.1',port=port,user='synthetic',dbname='novotent_xslx')
                import psycopg2
                from contextlib import closing
                with closing(psycopg2.connect(**credentials)) as db,db.cursor() as cur:
                    db.autocommit=True
                    cur.execute('SELECT * FROM example')
                    self.assertEqual(len(cur.description),3)
                    with self.assertRaises(ValueError):
                        migrate(credentials,columns+[dict(table='example',column='note',type='integer')])
                    cur.execute('SELECT * FROM example')
                    self.assertEqual(len(cur.description),3)
                    migrate(credentials,columns)
                    migrate(credentials,columns)
                    cur.execute('SELECT count(*),count(category) FROM example')
                    self.assertEqual(cur.fetchone(),(2,0))
                self.assertEqual(result['status'],'backup-restored-and-verified')
                self.assertEqual(result['tablesVerified'],1)
                self.assertFalse(result['databaseModified'])
                self.assertTrue((Path(result['backupDirectory'])/'postgres.dump').is_file())
                serialized=json.dumps(result)
                self.assertNotIn('synthetic-only',serialized)
                self.assertNotIn('synthetic-one',serialized)
            finally:
                if started:command(server/'bin/pg_ctl.exe',['-D',data,'-m','fast','-w','stop'],env)


if __name__=='__main__':unittest.main(verbosity=2)
