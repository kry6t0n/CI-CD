import json
from pathlib import Path
import tempfile
import unittest
from audit_vm_storage import audit, size
import operations_retention


class StorageAuditTests(unittest.TestCase):
    def test_inventory_leaves_data_and_credentials_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / 'deploy'
            ops = root / 'operations'
            ops.mkdir(parents=True)
            profile = root.parent / 'profile'
            (profile / 'Desktop').mkdir(parents=True)
            (root / 'active-production.json').write_text(json.dumps({'activeCommit': 'a'*40, 'activeRuntime': str(root)}))
            (ops / 'config.json').write_text(json.dumps({'source': str(root), 'password': 'private-marker'}))
            (profile / 'Desktop/test.zip').write_bytes(b'x' * 123)
            original = {str(p): p.read_bytes() for p in root.parent.rglob('*') if p.is_file()}
            report = audit(root, profile, operations_retention)
            self.assertEqual(report['retentionPlan']['candidates'], [])
            self.assertNotIn('private-marker', json.dumps(report))
            self.assertTrue(report['readOnly'])
            self.assertEqual(original, {str(p): p.read_bytes() for p in root.parent.rglob('*') if p.is_file()})
            item = next(row for row in report['largestEntries'] if row['path'].endswith('test.zip'))
            self.assertEqual(item['bytes'], 123)

    def test_links_do_not_expand_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / 'data').write_bytes(b'123')
            try:
                (root / 'loop').symlink_to(root, target_is_directory=True)
            except OSError:
                self.skipTest('Creating symlinks is unavailable')
            self.assertEqual(size(root), {'bytes': 3, 'files': 1, 'skippedLinks': 1, 'unreadable': 0})
