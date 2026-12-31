import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from designer_release import verify, load, package, package_local


class DesignerReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.archive = self.root / 'image.tar.gz'
        self.archive.write_bytes(b'synthetic image archive')
        self.meta = {'schema': 1, 'project': 'designer-web', 'commit': 'a' * 40,
                     'image': 'sha256:' + 'b' * 64,
                     'archive_sha256': hashlib.sha256(self.archive.read_bytes()).hexdigest()}
        self.save()

    def save(self):
        (self.root / 'release.json').write_text(json.dumps(self.meta), encoding='utf-8')

    @patch('designer_release.subprocess.Popen')
    @patch('designer_release.inspect_image')
    def test_local_package_pins_image_without_export_or_archive(self, inspect, process):
        inspect.return_value = {'Id': self.meta['image']}
        target = self.root / 'local'
        metadata = package_local('source', self.meta['commit'], target)
        self.assertEqual(metadata['schema'], 2)
        self.assertFalse((target / 'image.tar.gz').exists())
        self.assertEqual(load(target, self.meta['commit']), metadata)
        process.assert_not_called()

    @patch('designer_release.inspect_image')
    def test_local_manifest_rejects_mismatched_image(self, inspect):
        inspect.return_value = {'Id': self.meta['image']}
        target = self.root / 'local'
        package_local('source', self.meta['commit'], target)
        inspect.return_value = {'Id': 'sha256:' + 'c' * 64}
        with self.assertRaises(ValueError):
            load(target)

    def test_checks_expected_git_revision(self):
        self.assertEqual(verify(self.root, 'a' * 40), self.meta)
        with self.assertRaises(ValueError):
            verify(self.root, 'c' * 40)

    @patch('designer_release.docker')
    def test_corrupt_archive_never_reaches_docker(self, command):
        self.archive.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            load(self.root)
        command.assert_not_called()

    @patch('designer_release.docker')
    def test_rejects_an_unrelated_release(self, command):
        for key, value in (('project', 'other'), ('image', 'mutable:latest'), ('commit', '../bad')):
            old = self.meta[key]
            self.meta[key] = value
            self.save()
            with self.assertRaises(ValueError):
                load(self.root)
            self.meta[key] = old
        command.assert_not_called()

    @patch('designer_release.subprocess.Popen')
    @patch('designer_release.inspect_image')
    def test_reuses_verified_package_without_export(self, inspect, process):
        inspect.return_value = {'Id': self.meta['image']}
        self.assertEqual(package('source', self.meta['commit'], self.root), self.meta)
        process.assert_not_called()

    @patch('designer_release.inspect_image')
    def test_rejects_cached_image_mismatch(self, inspect):
        inspect.return_value = {'Id': 'sha256:' + 'c' * 64}
        with self.assertRaises(ValueError):
            package('source', self.meta['commit'], self.root)

    @patch('designer_release.inspect_image')
    def test_rejects_modified_cached_archive(self, inspect):
        inspect.return_value = {'Id': self.meta['image']}
        self.archive.write_bytes(b'changed archive')
        with self.assertRaises(ValueError):
            package('source', self.meta['commit'], self.root)

    @patch('designer_release.inspect_image')
    @patch('designer_release.docker')
    def test_loaded_image_must_match_manifest(self, command, inspect):
        inspect.return_value = {'Id': 'sha256:' + 'c' * 64}
        with self.assertRaises(ValueError):
            load(self.root)


if __name__ == '__main__':
    unittest.main()
