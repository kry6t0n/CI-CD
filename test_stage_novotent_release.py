import hashlib
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from stage_novotent_release import stage


class StageTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory();self.addCleanup(self.temporary.cleanup)
        self.root=Path(self.temporary.name).resolve()
        binary=self.root/'gh.exe';binary.write_bytes(b'not executed by the fake API')
        (self.root/'tools.json').write_text(json.dumps({'gh':str(binary)}),encoding='utf-8-sig')
        self.commit='a'*40;self.artifact_commit=self.commit;self.calls=[];self.failed=False;self.expired=False
        self.config={'repository':'example/project','branch':'test-release'}

    def runner(self,binary,args):
        self.calls.append(args)
        if args[0]=='api':
            url=args[-1]
            if '/runs?' in url:
                rows=[{'id':12,'head_sha':self.commit,'path':'.github/workflows/release.yml','head_branch':'test-release',
                       'status':'completed','conclusion':'failure' if self.failed else 'success','event':'push'},
                      {'id':11,'head_sha':'c'*40,'path':'.github/workflows/release.yml','head_branch':'test-release',
                       'status':'completed','conclusion':'success','event':'push'}]
                return json.dumps({'workflow_runs':rows})
            if '/artifacts?' in url:return json.dumps({'artifacts':[{'id':42,'name':'novotent-'+self.commit,'size_in_bytes':2000,'expired':self.expired}]})
            if url.endswith('/jobs'):return json.dumps({'jobs':[{'id':99,'steps':[{'number':3,'conclusion':'failure'}]}]})
            raise AssertionError('Unexpected API call')
        if args[:2]!=['run','download']:raise AssertionError('Staging must never execute application commands')
        destination=Path(args[args.index('--dir')+1])/'application.zip'
        payload={'build/index.html':b'<html>compiled test UI</html>',
                 'build/release.json':json.dumps({'commit':self.artifact_commit,'apiPrefix':'/__backend'}).encode(),
                 'backend/app.py':b'raise AssertionError("Backend must never run during staging")'}
        manifest={'schema':1,'project':'novotent','frontend':'production-build','commit':self.artifact_commit,
                  'files':{name:hashlib.sha256(data).hexdigest() for name,data in payload.items()}}
        with zipfile.ZipFile(destination,'w') as archive:
            for name,data in payload.items():archive.writestr(name,data)
            archive.writestr('release-manifest.json',json.dumps(manifest))
        return ''

    def test_download_integrity_reuse_and_tamper_detection(self):
        result=stage(self.root,self.config,runner=self.runner)
        self.assertEqual(result['status'],'artifact-staged');self.assertFalse(result['productionEnabled']);self.assertFalse(result['databaseAccessed'])
        result=stage(self.root,self.config,runner=self.runner);self.assertEqual(result['status'],'already-staged')
        self.assertEqual(sum(args[:2]==['run','download'] for args in self.calls),1)
        application=next((self.root/'incoming').glob('run-*/application'))
        (application/'backend/app.py').write_bytes(b'modified')
        with self.assertRaisesRegex(ValueError,'modified'):stage(self.root,self.config,runner=self.runner)

    def test_latest_failure_does_not_silently_download_older_success(self):
        self.failed=True;result=stage(self.root,self.config,runner=self.runner)
        self.assertEqual(result['status'],'build-not-successful');self.assertEqual(result['runId'],12)
        self.assertEqual(result['failedSteps'],[{'jobId':99,'stepNumber':3}])
        self.assertFalse(any(args[0]=='run' for args in self.calls));self.assertFalse((self.root/'incoming').exists())

    def test_commit_mismatch_is_never_published(self):
        self.artifact_commit='b'*40
        with self.assertRaisesRegex(ValueError,'identity'):stage(self.root,self.config,runner=self.runner)
        self.assertEqual(list((self.root/'incoming').iterdir()),[])

    def test_expired_artifact_is_not_downloaded(self):
        self.expired=True;result=stage(self.root,self.config,runner=self.runner)
        self.assertEqual(result['status'],'artifact-expired');self.assertFalse(any(args[0]=='run' for args in self.calls))
