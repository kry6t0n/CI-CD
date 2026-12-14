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
