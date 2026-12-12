import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from novotent_release import verify

class ArtifactTests(unittest.TestCase):
    def test_integrity_and_installed_bytes_and_tampering(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); archive=root/'release.zip'; payload=b'compiled POiSK'
            manifest={'schema':1,'project':'novotent','commit':'a'*40,'files':{'build/index.html':hashlib.sha256(payload).hexdigest()}}
            def package(data):
                with zipfile.ZipFile(archive,'w') as z:
                    z.writestr('build/index.html',data)
                    z.writestr('release-manifest.json',json.dumps(manifest))
            package(payload);verify(archive)
            (root/'build').mkdir();(root/'build/index.html').write_bytes(payload)
            verify(archive,root)
            (root/'build/index.html').write_bytes(b'old')
            with self.assertRaisesRegex(ValueError,'Installed checksum'):verify(archive,root)
            package(b'corrupted')
            with self.assertRaisesRegex(ValueError,'Archive checksum'):verify(archive)

    def test_zip_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            archive=Path(folder)/'release.zip'
            with zipfile.ZipFile(archive,'w') as z:
                z.writestr('../escape',b'x')
                z.writestr('release-manifest.json',json.dumps({'schema':1,'project':'novotent','commit':'a'*40,'files':{'../escape':hashlib.sha256(b'x').hexdigest()}}))
            with self.assertRaisesRegex(ValueError,'Unsafe'):verify(archive)
