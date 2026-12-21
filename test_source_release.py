import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from source_release import source_stage

class SourceStageTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        (self.root/'operations').mkdir()
        (self.root/'tools.json').write_text(json.dumps({'gh':'gh'}))
        (self.root/'operations/config.json').write_text(json.dumps({'python':'python','node':'node'}))
        self.commit='b'*40
        self.stage=self.root/'incoming'/f'run-{int(self.commit[:12],16)}-artifact-0-{self.commit[:12]}'
        self.app=self.stage/'application'
        self.app.mkdir(parents=True)
        (self.app/'example.txt').write_bytes(b'checked')
        self.manifest={'commit':self.commit,'files':{'example.txt':hashlib.sha256(b'checked').hexdigest()}}
        (self.stage/'release-manifest.json').write_text(json.dumps(self.manifest))
        (self.root/'operations/source-build-receipts.json').write_text(json.dumps({self.commit:hashlib.sha256((self.stage/'release-manifest.json').read_bytes()).hexdigest()}))
        self.config={'repository':'example/private','branch':'master'}

    def call(self):
        with patch('source_release.run_gh',return_value=json.dumps({'object':{'sha':self.commit}})) as api:
            result=source_stage(self.root,self.config)
        self.assertTrue(all('actions' not in str(call) for call in api.call_args_list))
        return result

    def test_reuses_only_exact_verified_package(self):
        self.assertEqual(self.call()['status'],'already-staged')

    def test_modified_or_extra_cached_files_are_blocked(self):
        (self.app/'extra.txt').write_text('bad')
        with self.assertRaisesRegex(ValueError,'package changed'):
            self.call()

    def test_rewritten_manifest_cannot_hide_a_changed_package(self):
        (self.app/'example.txt').write_bytes(b'changed')
        self.manifest['files']['example.txt']=hashlib.sha256(b'changed').hexdigest()
        (self.stage/'release-manifest.json').write_text(json.dumps(self.manifest))
        with self.assertRaisesRegex(ValueError,'package changed'):
            self.call()

    def test_side_branch_is_rejected(self):
        self.config['branch']='other'
        with self.assertRaisesRegex(ValueError,'branch'):
            self.call()

if __name__=='__main__':
    unittest.main()
