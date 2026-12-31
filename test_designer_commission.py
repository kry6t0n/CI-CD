import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from designer_commission import compact_bundle
from designer_release import verify


class CommissionTests(unittest.TestCase):
    @patch('designer_commission.docker')
    @patch('designer_release.inspect_image')
    def test_conversion_keeps_identity_updates_receipt_and_drops_only_verified_archive(self, inspect, command):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bundle = root / 'incoming' / ('a' * 40)
            bundle.mkdir(parents=True)
            archive = bundle / 'image.tar.gz'
            archive.write_bytes(b'validated image archive')
            metadata = {'schema': 1, 'project': 'designer-web', 'commit': 'a' * 40,
                        'image': 'sha256:' + 'b' * 64, 'archive_sha256': hashlib.sha256(archive.read_bytes()).hexdigest()}
            (bundle / 'release.json').write_text(json.dumps(metadata))
            (root / 'source-receipts.json').write_text('{}')
            inspect.return_value = {'Id': metadata['image']}
            actual = compact_bundle(root, bundle)
            self.assertEqual(actual['image'], metadata['image'])
            self.assertEqual(actual['schema'], 2)
            self.assertFalse(archive.exists())
            self.assertEqual(verify(bundle), actual)
            receipt = json.loads((root / 'source-receipts.json').read_text())
            self.assertEqual(receipt[metadata['commit']], hashlib.sha256((bundle / 'release.json').read_bytes()).hexdigest())
            command.assert_called_once_with('tag', metadata['image'], 'designer-source:' + metadata['commit'])


if __name__ == '__main__':
    unittest.main()
