import json,os,tempfile,time,unittest
from pathlib import Path
from source_release import cleanup_build_cache

class CacheCleanupTests(unittest.TestCase):
 def setup_tree(self,root):
  (root/'operations').mkdir()
  for i in range(5):
   p=root/'build-cache/frontend'/(str(i)*64)
   p.mkdir(parents=True);(p/'index.html').write_text('cached')
   os.utime(p,(time.time()-(20-i)*86400,)*2)
  for name in ['application-backup-any','backup-check-any','production-any','incoming/run-any','build-cache/node/key','build-cache/python/key']:
   p=root/name;p.mkdir(parents=True,exist_ok=True);(p/'keep').write_text('do not touch')
 def test_age_keep_two_dry_run_and_data_preservation(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp).resolve();self.setup_tree(root)
   planned=cleanup_build_cache(root,dry_run=True);self.assertEqual(len(planned['removed']),3)
   self.assertEqual(len(list((root/'build-cache/frontend').iterdir())),5)
   result=cleanup_build_cache(root);self.assertEqual(len(result['removed']),3)
   self.assertEqual(len(list((root/'build-cache/frontend').iterdir())),2)
   for name in ['application-backup-any','backup-check-any','production-any','incoming/run-any','build-cache/node/key','build-cache/python/key']:
    self.assertEqual((root/name/'keep').read_text(),'do not touch')
 def test_references_and_recent_cache_are_preserved(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp).resolve();self.setup_tree(root)
   ref=root/'build-cache/frontend'/('0'*64)
   (root/'operations/pending.json').write_text(json.dumps({'nested':[{'path':str(ref/'index.html')}]}))
   recent=root/'build-cache/frontend'/('1'*64);os.utime(recent,None)
   cleanup_build_cache(root)
   self.assertTrue(ref.exists());self.assertTrue(recent.exists())
 def test_links_and_corrupt_state_fail_closed(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp).resolve();self.setup_tree(root)
   (root/'operations/unknown.json').write_text('{')
   self.assertEqual(cleanup_build_cache(root)['status'],'cache-cleanup-skipped')
   self.assertEqual(len(list((root/'build-cache/frontend').iterdir())),5)
 def test_compiler_only_old_output_not_workspace_or_dependency_junction(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp).resolve();self.setup_tree(root)
   workspace=root/'build-cache/compiler'/('a'*64)/'workspace'
   output=workspace/'build';output.mkdir(parents=True);(output/'index.html').write_text('old')
   (workspace/'source.js').write_text('source');os.utime(output,(time.time()-30*86400,)*2)
   cleanup_build_cache(root)
   self.assertFalse(output.exists());self.assertTrue((workspace/'source.js').exists())

 def test_junction_inside_candidate_never_traverses_or_deletes_target(self):
  import subprocess
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp).resolve();self.setup_tree(root)
   target=root/'application-backup-any'
   candidate=root/'build-cache/frontend'/('0'*64)
   link=candidate/'linked-data'
   if os.name=='nt':subprocess.run(['cmd.exe','/c','mklink','/J',str(link),str(target)],check=True,capture_output=True)
   else:link.symlink_to(target,target_is_directory=True)
   os.utime(candidate,(time.time()-30*86400,)*2)
   try:
    report=cleanup_build_cache(root)
    self.assertTrue(candidate.exists());self.assertEqual((target/'keep').read_text(),'do not touch')
    self.assertIn(str(candidate.relative_to(root)),report['preserved'])
   finally:
    if os.name=='nt':link.rmdir()
    else:link.unlink()
