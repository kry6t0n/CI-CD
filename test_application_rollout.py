import json
from pathlib import Path
import tempfile
import unittest
import zipfile
import application_rollout as rollout


class RolloutTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base=Path(tmp.name).resolve()
        self.live,self.app,self.work=base/'live',base/'app',base/'work'
        for root in (self.live,self.app,self.work):
            (root/'backend/modules').mkdir(parents=True)
        self.files={}

    def change(self,name,old,new):
        if old is not None:(self.live/name).write_bytes(old)
        (self.app/name).write_bytes(new)
        self.files[name]=rollout.digest(self.app/name)

    def plan(self):
        return rollout.plan(self.live,self.app,self.files)

    def test_partial_install_restores_all_files(self):
        for name in ['backend/app.py','backend/modules/first.py','backend/modules/second.py']:
            self.change(name,b'x=1',b'x=2')
        names=self.plan()
        hashes=rollout.snapshot(self.live,self.work,names)
        for n in names[:2]:
            rollout.replace(self.live/n,self.app/n,self.files[n])
        rollout.restore(self.live,self.work,hashes)
        for n in names:self.assertEqual((self.live/n).read_bytes(),b'x=1')

    def test_ddl_blocked(self):
        self.change('backend/app.py',b'x=1',b'query="ALTER TABLE sample DROP COLUMN name"')
        with self.assertRaises(ValueError):self.plan()

    def test_broken_python(self):
        self.change('backend/app.py',b'x=1',b'def unfinished')
        with self.assertRaises(SyntaxError):self.plan()

    def test_unknown_files(self):
        self.change('backend/modules/unreviewed.py',None,b'x=2')
        with self.assertRaises(ValueError):self.plan()

    def test_reviewed_new_module_requires_exact_hash_and_rolls_back(self):
        from unittest.mock import patch
        name='backend/modules/gd_quote.py'
        self.change(name,None,b'x=2')
        with patch.dict(rollout.REVIEWED_NEW_MODULES,{name:self.files[name]}):
            names=self.plan()
            hashes=rollout.snapshot(self.live,self.work,names)
            rollout.replace(self.live/name,self.app/name,self.files[name])
            rollout.restore(self.live,self.work,hashes)
            self.assertFalse((self.live/name).exists())
        self.change(name,None,b'x=3')
        with self.assertRaisesRegex(ValueError,'New file needs review'):self.plan()

    def test_reviewed_name_does_not_authorize_later_ddl_change(self):
        self.change('backend/modules/gd_quote.py',b'x=1',b'sql="DROP TABLE gd_quote_jobs"')
        with self.assertRaisesRegex(ValueError,'schema-additions'):self.plan()

    def test_reviewed_new_module_still_must_compile(self):
        from unittest.mock import patch
        name='backend/modules/gd_quote.py'
        self.change(name,None,b'def unfinished')
        with patch.dict(rollout.REVIEWED_NEW_MODULES,{name:self.files[name]}):
            with self.assertRaises(SyntaxError):self.plan()

    def test_manifest_history(self):
        first=dict(table='example',column='amount',type='integer')
        self.change(rollout.SCHEMA,None,json.dumps([first]).encode())
        self.assertEqual(self.plan(),[rollout.SCHEMA])
        for bad in [dict(first,column=';'),dict(first,type='text default 1'),dict(first,sql='delete')]:
            self.change(rollout.SCHEMA,None,json.dumps([bad]).encode())
            with self.assertRaises(ValueError):self.plan()
        self.change(rollout.SCHEMA,json.dumps([first]).encode(),b'[]')
        with self.assertRaises(ValueError):self.plan()

    def test_workbook_contract(self):
        name='backend/modules/sample.xlsx'
        for root in [self.live,self.app]:
            with zipfile.ZipFile(root/name,'w') as z:
                z.writestr('xl/workbook.xml','<workbook><sheets><sheet name="'+root.name+'"/></sheets></workbook>')
        self.files[name]=rollout.digest(self.app/name)
        with self.assertRaises(ValueError):self.plan()

    def test_corrupted_source_refused(self):
        self.change('backend/modules/first.py',b'x=1',b'x=2')
        (self.app/'backend/modules/first.py').write_bytes(b'x=3')
        with self.assertRaises(ValueError):self.plan()

    def test_account_schema_is_additive_and_rollback_removes_only_new_manifest(self):
        schema={'version':1,'store':'hangar_chat_sqlite','tables':{'managed_users':{'username':'TEXT PRIMARY KEY','name':'TEXT'}}}
        self.change(rollout.USER_SCHEMA,None,json.dumps(schema).encode())
        self.change('backend/modules/auth_tokens.py',b'x=1',b'sql=\'CREATE TABLE IF NOT EXISTS "\'')
        names=self.plan()
        hashes=rollout.snapshot(self.live,self.work,names)
        for name in names:rollout.replace(self.live/name,self.app/name,self.files[name])
        rollout.restore(self.live,self.work,hashes)
        self.assertFalse((self.live/rollout.USER_SCHEMA).exists())
        self.assertEqual((self.live/'backend/modules/auth_tokens.py').read_bytes(),b'x=1')

    def test_account_schema_cannot_modify_chat_tables_or_existing_columns(self):
        schema={'version':1,'store':'hangar_chat_sqlite','tables':{'messages':{'id':'TEXT PRIMARY KEY'}}}
        self.change(rollout.USER_SCHEMA,None,json.dumps(schema).encode())
        with self.assertRaises(ValueError):self.plan()
        schema['tables']={'managed_users':{'username':'TEXT PRIMARY KEY','name':'TEXT'}}
        old=json.dumps(schema).encode()
        schema['tables']['managed_users']['name']='INTEGER'
        self.change(rollout.USER_SCHEMA,old,json.dumps(schema).encode())
        with self.assertRaises(ValueError):self.plan()

    def test_account_manifest_does_not_authorize_unrelated_ddl(self):
        schema={'version':1,'store':'hangar_chat_sqlite','tables':{'managed_users':{'username':'TEXT PRIMARY KEY'}}}
        self.change(rollout.USER_SCHEMA,None,json.dumps(schema).encode())
        self.change('backend/app.py',b'x=1',b'sql="DROP TABLE managed_users"')
        with self.assertRaises(ValueError):self.plan()
