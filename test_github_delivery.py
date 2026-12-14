import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from github_delivery import execute
from operations_integrity import inventory


class DeliveryTests(unittest.TestCase):
    def fixture(self,folder):
        root=Path(folder);ops=root/'operations';ops.mkdir();runtime=root/'runtime';(runtime/'deploy-cicd').mkdir(parents=True)
        (runtime/'backend.py').write_text('original backend')
        (runtime/'deploy-cicd/frontend.json').write_text(json.dumps({'commit':'1'*40,'build':'old-build','backendPort':987}))
        active={'activeRuntime':str(runtime),'activeCommit':'1'*40}
        (root/'active-production.json').write_text(json.dumps(active))
        (ops/'integrity-baseline.json').write_text(json.dumps({'active':{'root':str(runtime),'commit':'Испытание','files':inventory(runtime)}},ensure_ascii=False),encoding='utf-8')
        staged=root/'incoming/run-7-artifact-9';(staged/'application/build').mkdir(parents=True)
        (staged/'application/build/index.html').write_text('new frontend')
        (staged/'release-manifest.json').write_text(json.dumps({'commit':'2'*40,'files':{'backend.py':hashlib.sha256(b'original backend').hexdigest(),'build/index.html':hashlib.sha256(b'new frontend').hexdigest()}}))
        return root,runtime,active

    def test_check_does_not_change_application(self):
        with tempfile.TemporaryDirectory() as folder:
            root,runtime,active=self.fixture(folder)
            with patch('github_delivery.stage',return_value={'status':'artifact-staged','commit':'2'*40,'runId':7}):
                result=execute(root,{'mode':'check','commit':'2'*40,'runId':7},{'repository':'example/private','branch':'test','source':folder})
            self.assertFalse(result['productionChanged'])
            self.assertEqual(json.loads((root/'active-production.json').read_text()),active)

    def test_backend_change_is_blocked_before_switch(self):
        with tempfile.TemporaryDirectory() as folder:
            root,runtime,active=self.fixture(folder);(runtime/'backend.py').write_text('manual change')
            with patch('github_delivery.stage',return_value={'status':'artifact-staged','commit':'2'*40,'runId':7}):
                with self.assertRaises(ValueError):execute(root,{'mode':'frontend','commit':'2'*40,'runId':7},{'repository':'example/private','branch':'test','source':folder})
            self.assertEqual(json.loads((root/'active-production.json').read_text()),active)

    def test_requested_rehearsal_restores_pointer_and_queues_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            root,runtime,active=self.fixture(folder)
            def apply(*args):
                (runtime/'deploy-cicd/frontend.json').write_text(json.dumps({'commit':'2'*40,'build':'new-build'}))
                return {'status':'frontend-updated','build':'new-build'}
            with patch('github_delivery.stage',return_value={'status':'artifact-staged','commit':'2'*40,'runId':7}),patch('github_delivery.apply',side_effect=apply),patch('github_delivery.health',return_value=True):
                result=execute(root,{'mode':'rehearsal','commit':'2'*40,'runId':7},{'repository':'example/private','branch':'test','source':folder})
            self.assertEqual(result['status'],'frontend-rollback-verified')
            self.assertEqual(json.loads((runtime/'deploy-cicd/frontend.json').read_text())['commit'],'1'*40)
            self.assertEqual((runtime/'backend.py').read_text(),'original backend')


if __name__=='__main__':unittest.main(verbosity=2)

class ConstructorQueueTests(unittest.TestCase):
    def setUp(self):
        from constructor_worker import consume
        from github_delivery import queue_constructor, collect_constructor
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.ops = self.root / 'operations'
        self.ops.mkdir()
        self.state = {'runs': {}}
        self.request = {'commit': 'a'*40, 'runId': 7, 'mode': 'constructor-check'}
        self.consume = lambda: consume(self.root)
        self.queue = lambda: queue_constructor(self.ops,self.state,self.request)
        self.collect = lambda: collect_constructor(self.ops,self.state,'gh','example/private')

    def test_worker_must_be_online(self):
        with self.assertRaises(ValueError):
            self.queue()
        self.assertFalse(self.state['runs'])

    def test_application_check_result_cannot_confirm_update(self):
        self.request['mode']='application-update'
        self.consume()
        self.queue()
        with patch('constructor_worker.update',return_value={'status':'application-verified'}):
            self.consume()
        with patch('github_delivery.status') as status:
            self.collect()
            self.assertEqual(status.call_args.args[-2],'failure')

    def test_dispatch_once_even_if_status_fails(self):
        self.consume()
        self.queue()
        with patch('constructor_worker.update',return_value={'status':'constructor-verified'}) as update:
            self.consume()
            with patch('github_delivery.status',side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    self.collect()
            self.consume()
            update.assert_called_once()
        with patch('github_delivery.status') as status:
            self.assertTrue(self.collect())
            status.assert_called_once_with('gh','example/private','a'*40,'7','success','constructor-verified')
            self.assertFalse(self.collect())

    def test_expired_request_never_runs(self):
        self.consume()
        self.queue()
        with patch('github_delivery.status') as status, patch('github_delivery.time.time',return_value=9e9):
            self.collect()
            self.assertEqual(status.call_args.args[-1],'worker-request-expired')
        with patch('constructor_worker.update') as update:
            self.consume()
            update.assert_not_called()

    def test_crash_after_claim_never_replays(self):
        self.consume()
        self.queue()
        with patch('constructor_worker.update',side_effect=RuntimeError) as update:
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    self.consume()
            update.assert_called_once()
        with self.assertRaises(ValueError):
            self.queue()
