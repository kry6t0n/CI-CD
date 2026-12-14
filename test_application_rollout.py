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
