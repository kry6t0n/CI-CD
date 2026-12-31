import json
from pathlib import Path
import tempfile
import unittest

from designer_admin import persistent_summary


class PersistentSummaryTests(unittest.TestCase):
    def test_summary_is_stable_detects_changes_and_omits_contents_and_names(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mounts = {}
            for name in ('config', 'src-config', 'enhancements', 'backups'):
                directory = root / name
                directory.mkdir()
                (directory / 'private-example.json').write_text('synthetic-private-value')
                mounts[name] = str(directory)
            before = persistent_summary(mounts)
            self.assertEqual(before, persistent_summary(mounts))
            self.assertEqual(before['config']['files'], 1)
            serialized = json.dumps(before)
            for private in ('private-example.json', 'synthetic-private-value', str(root)):
                self.assertNotIn(private, serialized)
            (root / 'config/private-example.json').write_text('changed')
            after = persistent_summary(mounts)
            self.assertNotEqual(before['config'], after['config'])
            for name in ('src-config', 'enhancements', 'backups'):
                self.assertEqual(before[name], after[name])

    def test_missing_directory_is_not_reported_as_empty_verified_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            mounts = {name: str(Path(temporary) / name)
                      for name in ('config', 'src-config', 'enhancements', 'backups')}
            self.assertTrue(all('error' in value for value in persistent_summary(mounts).values()))


if __name__ == '__main__':
    unittest.main()
