import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from github_delivery import automatic

class SourceAutomaticTests(unittest.TestCase):
    def test_source_head_queues_without_actions_and_preserves_ancestry_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            ops=root/'operations';ops.mkdir()
            (root/'active-production.json').write_text(json.dumps({'activeCommit':'a'*40}))
            (ops/'constructor-worker.json').write_text(json.dumps({'heartbeat':time.time()}))
            cfg={'automaticApplicationUpdates':True,'buildProvider':'windows-source',
                 'repository':'example/private','branch':'master','allowedActors':['owner']}
            state={'runs':{}}
            replies=[{'object':{'sha':'b'*40}},{'committer':{'login':'web-flow'},'author':{'login':'owner'},'commit':{'verification':{'verified':True}}},{'status':'ahead'}]
            with patch('github_delivery.run_gh',side_effect=[json.dumps(r) for r in replies]) as gh, patch('github_delivery.status'):
                self.assertTrue(automatic(root,ops,state,'gh',cfg))
            self.assertTrue(all('/actions/' not in str(c) for c in gh.call_args_list))
            request=json.loads((ops/'constructor-pending.json').read_text())
            self.assertEqual(request['mode'],'application-check')
            self.assertEqual(request['commit'],'b'*40)
            self.assertTrue(request['automatic'])

    def test_unrecognized_author_cannot_queue_or_build(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);ops=root/'operations';ops.mkdir()
            (root/'active-production.json').write_text(json.dumps({'activeCommit':'a'*40}))
            cfg={'automaticApplicationUpdates':True,'buildProvider':'windows-source',
                 'repository':'example/private','branch':'master','allowedActors':['owner']}
            replies=[{'object':{'sha':'b'*40}},{'committer':{'login':'stranger'}}]
            with patch('github_delivery.run_gh',side_effect=[json.dumps(r) for r in replies]):
                self.assertTrue(automatic(root,ops,{'runs':{}},'gh',cfg))
            self.assertFalse((ops/'constructor-pending.json').exists())

if __name__=='__main__':
    unittest.main()
