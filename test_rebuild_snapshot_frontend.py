import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from rebuild_snapshot_frontend import rebuild


@unittest.skipUnless(shutil.which('node'),'Node required')
class SnapshotBuildTests(unittest.TestCase):
    def fixture(self,base):
        source=base/'installed';work=base/'work';runtime=work/'previous'
        for path in (source/'node_modules/react-scripts/scripts',runtime/'src',runtime/'public'):path.mkdir(parents=True)
        (work/'.vm-rehearsal-only').write_text('synthetic')
        lock=json.dumps({'packages':{'node_modules/react-scripts':{'version':'0.0.0-test'}}})
        (source/'package-lock.json').write_text(lock);(runtime/'package-lock.json').write_text(lock)
        (runtime/'package.json').write_text('{}');(runtime/'src/index.js').write_text('// synthetic')
        (source/'node_modules/react-scripts/package.json').write_text('{"version":"0.0.0-test"}')
        (source/'.env').write_text('EXAMPLE=synthetic-private-setting')
        (source/'node_modules/.cache').mkdir();(source/'node_modules/.cache/stale').write_text('stale')
        script="""const fs=require('fs'),net=require('net');
if(process.env.DB_PRIMARY_PASSWORD||fs.existsSync('.env'))throw Error('Unexpected configuration');
if(process.env.REACT_APP_API_PRIMARY_URL!='/__backend')throw Error('Wrong API');
let blocked=false;try{new net.Socket().connect(1,'127.0.0.1');}catch(e){blocked=e.message.includes('Network disabled');}
if(!blocked)throw Error('Build network guard missing');
fs.mkdirSync('build');fs.writeFileSync('build/index.html','synthetic compiled fixture');"""
        (source/'node_modules/react-scripts/scripts/build.js').write_text(script)
        return source,work,runtime

    def test_copied_cache_no_secrets_no_stale_build_cache_and_no_network(self):
        with tempfile.TemporaryDirectory() as folder:
            source,work,runtime=self.fixture(Path(folder).resolve())
            lock=json.loads((source/'package-lock.json').read_text())
            (source/'package-lock.json').write_text(json.dumps(lock,indent=4)+'\n')
            with patch.dict(os.environ,DB_PRIMARY_PASSWORD='synthetic-must-not-leak'):
                identity=rebuild(runtime,source,work,Path(__file__).resolve().parent,lambda phase:None)
            self.assertEqual(len(identity),40)
            self.assertFalse((runtime/'node_modules/.cache/stale').exists())
            self.assertTrue((source/'node_modules/.cache/stale').exists())
            self.assertEqual(json.loads((runtime/'build/release.json').read_text())['identityKind'],'snapshot-source-hash')

    def test_dependency_lock_mismatch_stops_before_any_build(self):
        with tempfile.TemporaryDirectory() as folder:
            source,work,runtime=self.fixture(Path(folder).resolve())
            (source/'package-lock.json').write_text('{}')
            with self.assertRaises(ValueError):rebuild(runtime,source,work,Path(__file__).resolve().parent,lambda phase:None)
            self.assertFalse((runtime/'node_modules').exists())


if __name__=='__main__':unittest.main(verbosity=2)
