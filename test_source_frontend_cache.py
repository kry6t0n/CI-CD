import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from source_release import cached_frontend,source_workspace,compiler_workspace


class FrontendCacheTests(unittest.TestCase):
    def test_compiler_path_stays_stable_and_deleted_sources_do_not_linger(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();checkout=root/'checkout';checkout.mkdir()
            modules=root/'build-cache/node/key/node_modules';modules.mkdir(parents=True)
            if __import__('os').name=='nt':__import__('subprocess').run(['cmd.exe','/c','mklink','/J',str(checkout/'node_modules'),str(modules)],check=True,capture_output=True)
            else:(checkout/'node_modules').symlink_to(modules,target_is_directory=True)
            for name,text in [('package.json','{}'),('package-lock.json','{}'),('App.js','one'),('removed.js','old')]:
                (checkout/name).write_text(text)
            names=['package.json','package-lock.json','App.js','removed.js']
            first=compiler_workspace(checkout,root,names,{'node':'test'})
            timestamp=(first/'App.js').stat().st_mtime_ns
            second=compiler_workspace(checkout,root,names,{'node':'test'})
            self.assertEqual(first,second)
            self.assertEqual((second/'App.js').stat().st_mtime_ns,timestamp)
            (checkout/'App.js').write_text('two');names.remove('removed.js')
            compiler_workspace(checkout,root,names,{'node':'test'})
            self.assertEqual((first/'App.js').read_text(),'two')
            self.assertFalse((first/'removed.js').exists())
            (first/'unexpected.js').write_text('untracked')
            with self.assertRaisesRegex(ValueError,'Unexpected compiler source file'):compiler_workspace(checkout,root,names,{'node':'test'})

    def test_reuse_invalidation_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'operations').mkdir();checkout=root/'checkout';(checkout/'src').mkdir(parents=True)
            (checkout/'backend').mkdir();(checkout/'backend/app.py').write_text('version=1')
            (checkout/'src/App.js').write_text('first');(checkout/'package.json').write_text('{}')
            tracked=['src/App.js','package.json','backend/app.py']
            def build(path,**kwargs):
                (path/'build').mkdir();(path/'build/index.html').write_text('compiled')
                (path/'build/release.json').write_text(json.dumps({'commit':'old','apiPrefix':'/__backend'}))
            def clear():
                for file in (checkout/'build').iterdir():file.unlink()
                (checkout/'build').rmdir()
            with patch('source_release.build_frontend',side_effect=build) as builder:
                cached_frontend(checkout,root,'a'*40,tracked);clear()
                (checkout/'backend/app.py').write_text('version=2')
                cached_frontend(checkout,root,'b'*40,tracked)
                self.assertEqual(builder.call_count,1)
                self.assertEqual(json.loads((checkout/'build/release.json').read_text())['commit'],'b'*40)
                clear();(checkout/'src/App.js').write_text('second')
                cached_frontend(checkout,root,'c'*40,tracked)
                self.assertEqual(builder.call_count,2);clear()
                for file in (root/'build-cache/frontend').rglob('index.html'):file.write_text('tampered')
                with self.assertRaisesRegex(ValueError,'cache changed'):cached_frontend(checkout,root,'d'*40,tracked)

    def test_failed_checkout_cleanup_keeps_shared_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);incoming=root/'incoming';incoming.mkdir();cache=root/'build-cache/node/key/node_modules';cache.mkdir(parents=True)
            sentinel=cache/'keep.txt';sentinel.write_text('preserved')
            with self.assertRaises(RuntimeError):
                with source_workspace(incoming) as work:
                    checkout=Path(work)/'checkout';checkout.mkdir()
                    if __import__('os').name=='nt':
                        __import__('subprocess').run(['cmd.exe','/c','mklink','/J',str(checkout/'node_modules'),str(cache)],check=True,capture_output=True)
                    else:(checkout/'node_modules').symlink_to(cache,target_is_directory=True)
                    raise RuntimeError('test failure')
            self.assertEqual(sentinel.read_text(),'preserved')
