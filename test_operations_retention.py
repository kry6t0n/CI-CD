import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from operations_retention import cleanup


class RetentionTests(unittest.TestCase):
    def fixture(self, folder):
        root = Path(folder).resolve()
        (root / 'operations').mkdir()
        (root / 'active-production.json').write_text('{}')
        for i in range(5):
            for prefix in ('backup-check-', 'application-backup-'):
                path = root / (prefix + str(i).zfill(32))
                path.mkdir()
                if prefix == 'backup-check-':
                    (path / 'postgres.dump').write_bytes(b'synthetic')
                    (path / 'verification.json').write_text(json.dumps({'status': 'backup-restored-and-verified',
                        'sourceReadOnly': True, 'restoreTarget': 'new-loopback-cluster', 'databaseModified': False,
                        'dumpBytes': 9, 'dumpSha256': hashlib.sha256(b'synthetic').hexdigest()}))
                else:
                    for name in ('snapshot', 'restore-rehearsal'):
                        (path / name).mkdir()
                        (path / name / 'settings.json').write_bytes(b'synthetic')
                    (path / 'private-manifest.json').write_text(json.dumps({'schema': 1, 'sourceBackupSchema': 2,
                        'files': {'settings.json': hashlib.sha256(b'synthetic').hexdigest()}}))
                stamp = time.time() - (20 - i) * 86400
                os.utime(path, (stamp, stamp))
        return root

    def test_keeps_three_verified_copies_of_each_kind(self):
        with tempfile.TemporaryDirectory() as folder:
            root = self.fixture(folder)
            result = cleanup(root)
            self.assertEqual(len(result['removed']), 4)
            self.assertEqual(len(list(root.glob('backup-check-*'))), 3)
            self.assertEqual(len(list(root.glob('application-backup-*'))), 3)

    def test_active_references_are_protected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = self.fixture(folder)
            active = root / ('application-backup-' + '0' * 32) / 'snapshot'
            (root / 'active-production.json').write_text(json.dumps({'stateBackup': str(active)}))
            cleanup(root)
            self.assertTrue(active.is_dir())

    def test_corrupted_and_unrestored_copies_are_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            root = self.fixture(folder)
            bad = root / ('backup-check-' + '0' * 32)
            (bad / 'postgres.dump').write_bytes(b'changed')
            unrestored = root / ('application-backup-' + '0' * 32)
            (unrestored / 'restore-rehearsal/settings.json').unlink()
            cleanup(root)
            self.assertTrue(bad.is_dir())
            self.assertTrue(unrestored.is_dir())

    def test_pending_update_defers_deletion(self):
        with tempfile.TemporaryDirectory() as folder:
            root = self.fixture(folder)
            (root / 'operations/constructor-running.json').write_text('{}')
            self.assertEqual(cleanup(root)['status'], 'retention-deferred')
            self.assertEqual(len(list(root.glob('backup-check-*'))), 5)

    def test_dry_run_does_not_remove_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = self.fixture(folder)
            self.assertEqual(len(cleanup(root, dry_run=True)['removed']), 4)
            self.assertEqual(len(list(root.glob('backup-check-*'))), 5)

    def test_shortage_can_clean_recent_excess_but_keeps_three(self):
        with tempfile.TemporaryDirectory() as folder:
            root = self.fixture(folder)
            for path in root.glob('backup-check-*'):
                os.utime(path, None)
            with patch('operations_retention.shutil.disk_usage') as usage:
                usage.return_value.free = 0
                cleanup(root)
            self.assertEqual(len(list(root.glob('backup-check-*'))), 3)
