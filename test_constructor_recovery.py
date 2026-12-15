import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from constructor_recovery import recover
from constructor_worker import result_path


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.ops=self.root/'operations';self.ops.mkdir()
        self.request={'runId':7,'commit':'a'*40,'mode':'application-update','automatic':True}
        self.write('operations/constructor-running.json',self.request)
        self.write('operations/delivery-state.json',{'runs':{'7':{'request':self.request}}})
        self.write('active-production.json',{'activeCommit':'a'*40,'activeRuntime':str(self.root/'runtime')})

    def write(self,path,value):
        (self.root/path).write_text(json.dumps(value),encoding='utf-8')

    def test_completed_attempt_is_collected_without_repeating_update(self):
        receipt=result_path(self.ops,self.request)
        receipt.write_text(json.dumps({**self.request,'status':'application-production-updated'}))
        with patch('constructor_recovery.health',return_value=True):self.assertTrue(recover(self.root))
        self.assertFalse((self.ops/'constructor-running.json').exists())

    def test_unrelated_receipt_cannot_clear_claim(self):
        result_path(self.ops,self.request).write_text(json.dumps({'runId':8,'commit':'b'*40}))
        with self.assertRaises(ValueError):recover(self.root)
        self.assertTrue((self.ops/'constructor-running.json').exists())

    def test_finished_report_requires_live_health(self):
        self.write('operations/constructor-update-report.json',{'finished':True,'safeTerminal':True,'requestRunId':7,
                   'requestMode':'application-update','status':'application-production-updated'})
        with patch('constructor_recovery.health',return_value=False):
            with self.assertRaises(ValueError):recover(self.root)
        self.assertTrue((self.ops/'constructor-running.json').exists())
        with patch('constructor_recovery.health',return_value=True):self.assertTrue(recover(self.root))

    def test_changed_backup_blocks_interrupted_cutover(self):
        work=self.root/('constructor-update-'+'a'*32);work.mkdir()
        runtime=self.root/'runtime';runtime.mkdir()
        self.write('operations/constructor-checkpoint.json',{**self.request,'phase':'cutover','attemptId':'test',
                   'fileBackup':str(work),'runtime':str(runtime)})
        (work/'before.json').write_text(json.dumps({'active':{'activeRuntime':str(runtime)}}))
        (work/'file-hashes.json').write_text(json.dumps({'backend/app.py':'a'*64}))
        with self.assertRaises((ValueError,FileNotFoundError)):recover(self.root)
        self.assertTrue((self.ops/'constructor-running.json').exists())
