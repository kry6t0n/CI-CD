import json
import os
from pathlib import Path
import tempfile
import unittest

from deploykit import Pilot, local_request, tree_digest, write_json
from pilot_fixture import fixture


class DeployTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='deploykit-test-')
        self.root = Path(self.temporary.name).resolve()

    def tearDown(self):
        self.temporary.cleanup()

    def test_success_and_verified_backup_restores_to_separate_folder(self):
        with fixture(self.root) as state:
            pilot = Pilot(self.root)
            before = tree_digest(self.root / 'data')
            result = pilot.deploy(self.root / 'incoming/good')
            self.assertEqual(result['status'], 'success')
            self.assertEqual(state['active'], result['candidate'])
            self.assertFalse(state['paused'])
            self.assertEqual(tree_digest(self.root / 'data'), before)
            backup = pilot.restore_snapshot(result['run'], 'verification')
            self.assertEqual(tree_digest(backup / 'data'), before)
            self.assertEqual((backup / 'release/app.txt').read_text(), 'old')
            self.assertEqual((backup / 'shared/settings.txt').read_text(), 'synthetic test settings')
            self.assertEqual(state['notifications'][0]['status'], 'success')
            self.assertEqual(state['events'][:7], ['quiesce','export_data','verify_backup','start_candidate','candidate_check','switch','post_check'])

    def test_failed_start_or_health_keeps_previous_application(self):
        for failure in ('start_candidate', 'candidate_check'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as folder, fixture(folder, failure) as state:
                root = Path(folder).resolve()
                result = Pilot(root).deploy(root / 'incoming/good')
                self.assertEqual(result['status'], 'rejected')
                self.assertEqual(state['active'], 'old')
                self.assertEqual(json.loads((root / 'current.json').read_text())['release'], 'old')
                self.assertFalse(state['paused'])
                self.assertNotIn('switch', state['events'])

    def test_failed_postcheck_and_partial_switch_roll_back_without_replacing_data(self):
        for failure in ('post_check', 'switch'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as folder, fixture(folder, failure) as state:
                root = Path(folder).resolve();before = tree_digest(root / 'data')
                result = Pilot(root).deploy(root / 'incoming/good')
                self.assertEqual(result['status'], 'rolled_back')
                self.assertEqual(state['active'], 'old')
                self.assertEqual(tree_digest(root / 'data'), before)
                self.assertIn('rollback', state['events'])
                self.assertFalse(state['paused'])
                self.assertEqual(state['notifications'][0]['status'], 'rolled_back')

    def test_failed_rollback_is_not_reported_as_success_and_blocks_next_deploy(self):
        with fixture(self.root, 'rollback') as state:
            pilot = Pilot(self.root);result = pilot.deploy(self.root / 'incoming/good')
            self.assertEqual(result['status'], 'recovery_required')
            self.assertIn('rollback', result['recovery_errors'])
            self.assertTrue(state['paused'])
            with self.assertRaisesRegex(ValueError, 'manual recovery'):
                pilot.deploy(self.root / 'incoming/good')

    def test_notification_outage_keeps_event_for_retry(self):
        with fixture(self.root, offline_notifications=True):
            pilot = Pilot(self.root);result = pilot.deploy(self.root / 'incoming/good')
            event = self.root / 'outbox' / (result['run'] + '.json')
            self.assertFalse(json.loads(event.read_text(encoding='utf-8'))['delivered'])
            self.assertEqual(result['status'], 'success')
        with fixture(self.root) as state:
            Pilot(self.root).flush_notifications()
            self.assertEqual(len(state['notifications']), 1)
            Pilot(self.root).flush_notifications()
            self.assertEqual(len(state['notifications']), 1)

    def test_concurrent_deploy_is_rejected(self):
        with fixture(self.root):
            pilot = Pilot(self.root)
            with pilot.lock(), self.assertRaises(FileExistsError):
                pilot.deploy(self.root / 'incoming/good')

    def test_interrupted_journal_blocks_new_deployment(self):
        with fixture(self.root):
            write_json(self.root / 'journal.json', {'status':'switching'})
            with self.assertRaisesRegex(ValueError, 'manual recovery'):
                Pilot(self.root).deploy(self.root / 'incoming/good')

    def test_hook_does_not_inherit_database_or_mail_credentials(self):
        import sys
        with fixture(self.root):
            pilot = Pilot(self.root)
            pilot.config['hooks']['inspect'] = [sys.executable, '-c',
                "import os; assert 'DB_PRIMARY_PASSWORD' not in os.environ; assert 'SMTP_PASSWORD' not in os.environ; assert os.environ['DEPLOY_ENV']=='test'"]
            from unittest.mock import patch
            with patch.dict(os.environ, {'DB_PRIMARY_PASSWORD':'synthetic', 'SMTP_PASSWORD':'synthetic'}):
                pilot.hook('inspect', self.root / 'releases/old', 'env-test', self.root / 'data')

    def test_corrupted_backup_is_rejected(self):
        with fixture(self.root):
            pilot = Pilot(self.root);result = pilot.deploy(self.root / 'incoming/good')
            (self.root / 'backups' / result['run'] / 'data/orders.txt').write_text('corruption')
            with self.assertRaisesRegex(ValueError, 'integrity'):
                pilot.restore_snapshot(result['run'], 'bad-restore')

    def test_backup_verifier_cannot_modify_snapshot_silently(self):
        import sys
        with fixture(self.root) as state:
            pilot=Pilot(self.root)
            pilot.config['hooks']['verify_backup']=[sys.executable,'-c',
                "import os,pathlib; (pathlib.Path(os.environ['DEPLOY_DATA'])/'unexpected.txt').write_text('test-only')"]
            result=pilot.deploy(self.root/'incoming/good')
            self.assertEqual(result['status'],'rejected')
            self.assertNotIn('start_candidate',state['events'])

    def test_sqlite_wal_backup_is_consistent_and_restorable(self):
        import sqlite3
        import sys
        from contextlib import closing
        with fixture(self.root):
            database=self.root/'data/queue.db'
            with closing(sqlite3.connect(database)) as live:
                live.execute('PRAGMA journal_mode=WAL')
                live.execute('CREATE TABLE jobs(value TEXT)')
                live.execute("INSERT INTO jobs VALUES('synthetic job')");live.commit()
                pilot=Pilot(self.root)
                pilot.config['hooks']['export_data']=[sys.executable,'-c',
                    "import os,pathlib,sqlite3; p=pathlib.Path(os.environ['DEPLOY_DATA'])/'queue.db'; s=sqlite3.connect(p); d=sqlite3.connect(str(p)+'.backup'); s.backup(d); d.close(); s.close()"]
                result=pilot.deploy(self.root/'incoming/good')
                self.assertEqual(result['status'],'success',result)
                restored=pilot.restore_snapshot(result['run'],'sqlite-restore')
                with closing(sqlite3.connect('file:'+(restored/'data/queue.db').as_posix()+'?mode=ro&immutable=1',uri=True)) as check:
                    self.assertEqual(check.execute('SELECT value FROM jobs').fetchall(),[('synthetic job',)])
                self.assertFalse(any((restored/'data').glob('*-wal')))

    def test_live_sqlite_without_backup_export_blocks_deployment(self):
        import sqlite3
        from contextlib import closing
        with fixture(self.root) as state:
            with closing(sqlite3.connect(self.root/'data/queue.db')) as db:
                db.execute('CREATE TABLE jobs(value TEXT)')
            result=Pilot(self.root).deploy(self.root/'incoming/good')
            self.assertEqual(result['status'],'rejected')
            self.assertNotIn('start_candidate',state['events'])

    def test_backup_failure_prevents_starting_candidate(self):
        for failure in ('quiesce', 'export_data', 'verify_backup'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as folder, fixture(folder, failure) as state:
                root = Path(folder).resolve()
                result = Pilot(root).deploy(root / 'incoming/good')
                self.assertEqual(result['status'], 'rejected')
                self.assertNotIn('start_candidate', state['events'])
                self.assertEqual(state['active'], 'old')
                self.assertFalse(state['paused'])

    def test_hanging_hook_times_out_and_keeps_old_release(self):
        import sys
        with fixture(self.root) as state:
            pilot = Pilot(self.root)
            pilot.config['hooks']['start_candidate'] = [sys.executable, '-c', 'import time; time.sleep(3)']
            pilot.config['hook_timeouts'] = {'start_candidate': 1}
            result = pilot.deploy(self.root / 'incoming/good')
            self.assertEqual(result['status'], 'rejected')
            self.assertEqual(result['failure'], 'TimeoutExpired')
            self.assertEqual(state['active'], 'old')

    def test_production_profile_is_blocked(self):
        with fixture(self.root):
            config = json.loads((self.root / 'project.json').read_text())
            config['environment'] = 'production';write_json(self.root / 'project.json', config)
            with self.assertRaisesRegex(ValueError, 'Production is disabled'):
                Pilot(self.root)

    def test_marker_required(self):
        with fixture(self.root):
            (self.root / '.deploykit-test-only').unlink()
            with self.assertRaises(ValueError):
                Pilot(self.root)

    def test_artifact_outside_workspace_is_blocked(self):
        with fixture(self.root), self.assertRaises(ValueError):
            Pilot(self.root).deploy(self.root / 'data')

    def test_links_in_artifacts_are_blocked(self):
        with fixture(self.root):
            try:
                (self.root / 'incoming/good/link').symlink_to(self.root / 'data/orders.txt')
            except OSError:
                self.skipTest('Host does not grant symlink creation')
            with self.assertRaises(ValueError):
                tree_digest(self.root / 'incoming/good')

    def test_external_notifications_are_blocked(self):
        for url in ('http://192.0.2.1/notify', 'https://example.com', 'http://localhost/notify'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                local_request(url)

    def test_project_workspaces_are_isolated(self):
        with fixture(self.root), tempfile.TemporaryDirectory() as other, fixture(other) as state:
            before = tree_digest(Path(other).resolve() / 'data')
            Pilot(self.root).deploy(self.root / 'incoming/good')
            self.assertEqual(state['events'], [])
            self.assertEqual(tree_digest(Path(other).resolve() / 'data'), before)

    def test_project_catalog_has_no_live_targets_or_notification_credentials(self):
        catalog = json.loads(Path(__file__).with_name('projects.json').read_text(encoding='utf-8'))
        self.assertFalse(catalog['production_enabled'])
        self.assertEqual(catalog['environment'], 'test')
        self.assertEqual({p['id'] for p in catalog['projects']}, {'novotent', 'designer', 'transcriber'})
        self.assertTrue(all(p['test_target'] is None and p['status']=='not-connected' for p in catalog['projects']))
        self.assertFalse(catalog['notifications']['credentials_configured'])

    def test_hot_switch_keeps_one_client_url_and_old_app_alive(self):
        import threading
        import time
        with fixture(self.root) as state:
            gateway = state['gateway'];observed = [];errors = [];stop = threading.Event()
            self.assertEqual(local_request(gateway)['release'], 'old')

            def traffic():
                while not stop.is_set():
                    try:
                        observed.append(local_request(gateway)['release'])
                    except Exception as error:
                        errors.append(type(error).__name__)
                    stop.wait(.02)

            client = threading.Thread(target=traffic, daemon=True);client.start()
            try:
                result = Pilot(self.root).deploy(self.root / 'incoming/good')
                self.assertEqual(result['status'], 'success')
                time.sleep(.15)
                self.assertEqual(local_request(gateway)['release'], result['candidate'])
                self.assertEqual(local_request(state['apps']['old'] + '/health')['release'], 'old')
            finally:
                stop.set();client.join(timeout=5)
            self.assertFalse(errors)
            self.assertIn('old', observed)
            self.assertIn(result['candidate'], observed)

    def test_rejected_candidate_does_not_change_client_url(self):
        with fixture(self.root, 'candidate_check') as state:
            gateway = state['gateway']
            result = Pilot(self.root).deploy(self.root / 'incoming/good')
            self.assertEqual(result['status'], 'rejected')
            self.assertEqual(local_request(gateway)['release'], 'old')

    def test_rollback_restores_previous_app_at_same_client_url(self):
        with fixture(self.root, 'post_check') as state:
            gateway = state['gateway']
            result = Pilot(self.root).deploy(self.root / 'incoming/good')
            self.assertEqual(result['status'], 'rolled_back')
            self.assertEqual(local_request(gateway)['release'], 'old')


if __name__ == '__main__':
    unittest.main(verbosity=2)
