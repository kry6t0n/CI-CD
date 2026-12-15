import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from github_delivery import automatic, collect_constructor, queue_constructor
from constructor_worker import consume, result_path


class AutomaticTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ops = self.root / 'operations'
        self.ops.mkdir()
        self.cfg = {'automaticApplicationUpdates': True, 'repository': 'example/private', 'branch': 'master',
                    'acceptAfter': '2026-01-01T00:00:00Z', 'allowedActors': ['approved']}
        (self.ops / 'delivery-config.json').write_text(json.dumps(self.cfg))
        (self.root / 'active-production.json').write_text(json.dumps({'activeCommit': 'a'*40}))
        (self.ops / 'constructor-worker.json').write_text(json.dumps({'heartbeat': time.time()}))
        self.state = {'runs': {}}
        self.run = {'id': 7, 'path': '.github/workflows/release.yml', 'head_branch': 'master',
                    'head_sha': 'b'*40, 'event': 'push', 'created_at': '2026-12-14T00:00:00Z',
                    'actor': {'login': 'approved'}, 'status': 'completed', 'conclusion': 'success'}

    def poll(self, comparison='ahead'):
        replies = [{'object': {'sha': 'b'*40}}, {'workflow_runs': [self.run]}, {'status': comparison}]
        with patch('github_delivery.run_gh', side_effect=[json.dumps(r) for r in replies]), patch('github_delivery.status'):
            return automatic(self.root, self.ops, self.state, 'gh', self.cfg)

    def test_main_push_queues_preflight_only(self):
        self.assertTrue(self.poll())
        request = self.state['runs']['7']['request']
        self.assertEqual(request['mode'], 'application-check')
        self.assertTrue(request['automatic'])

    def test_side_branch_and_unknown_actor_cannot_deploy(self):
        for field, value in [('head_branch', 'test'), ('actor', {'login': 'stranger'})]:
            original = self.run[field]
            self.run[field] = value
            self.assertFalse(self.poll())
            self.assertFalse(self.state['runs'])
            self.run[field] = original

    def test_diverged_or_older_main_cannot_replace_production(self):
        self.poll('diverged')
        self.assertEqual(self.state['runs']['7']['status'], 'ancestry-blocked')
        self.assertFalse((self.ops / 'constructor-pending.json').exists())

    def test_failed_ci_does_not_queue_work(self):
        self.run['conclusion'] = 'failure'
        self.poll()
        self.assertEqual(self.state['runs']['7']['status'], 'ci-not-successful')
        self.assertFalse((self.ops / 'constructor-pending.json').exists())

    def test_offline_worker_does_not_consume_release(self):
        (self.ops / 'constructor-worker.json').unlink()
        self.poll()
        self.assertFalse(self.state['runs'])

    def test_preflight_and_update_have_different_receipts(self):
        self.poll()
        request = self.state['runs']['7']['request']
        # Persist the state supplied by the monitor to the actual worker.
        with patch('constructor_worker.update', return_value={'status': 'application-verified', 'changedModules': ['backend/app.py']}):
            consume(self.root)
        with patch('github_delivery.status'):
            collect_constructor(self.ops, self.state, 'gh', self.cfg['repository'])
        self.assertEqual(self.state['runs']['7']['status'], 'preflight-complete')
        with patch('github_delivery.run_gh',return_value=json.dumps({'object':{'sha':'b'*40}})):
            collect_constructor(self.ops, self.state, 'gh', self.cfg['repository'])
        updated = self.state['runs']['7']['request']
        self.assertEqual(updated['mode'], 'application-update')
        self.assertNotEqual(result_path(self.ops, request), result_path(self.ops, updated))
        self.assertTrue(collect_constructor(self.ops, self.state, 'gh', self.cfg['repository']))
        self.assertEqual(self.state['runs']['7']['status'], 'waiting-worker')

    def test_frontend_only_release_avoids_backend_restart(self):
        self.poll()
        with patch('constructor_worker.update', return_value={'status': 'application-verified', 'changedModules': []}):
            consume(self.root)
        with patch('github_delivery.status'):
            collect_constructor(self.ops, self.state, 'gh', self.cfg['repository'])
        with patch('github_delivery.execute', return_value={'status': 'frontend-updated'}) as execute, patch('github_delivery.run_gh',return_value=json.dumps({'object':{'sha':'b'*40}})):
            collect_constructor(self.ops, self.state, 'gh', self.cfg['repository'])
        self.assertEqual(execute.call_args.args[1]['mode'], 'frontend')
        self.assertFalse((self.ops / 'constructor-pending.json').exists())
