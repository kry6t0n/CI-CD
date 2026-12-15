"""An agent upgrade must replace the backup API used by the new worker."""
import ast
import hashlib
import inspect
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import install_delivery_agent as installer


class InstallerDependencyTests(unittest.TestCase):
    def test_old_backup_helper_is_upgraded_with_the_migration_worker(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);ops=root/'operations';ops.mkdir()
            old=b'def verify_backup(project,root,server,client): return {}\n'
            (ops/'verify_database_backup.py').write_bytes(old)
            (ops/'config.json').write_text(json.dumps({'source':str(root/'application')}))
            (root/'tools.json').write_text(json.dumps({'gh':'unused-gh'}))
            (root/'active-production.json').write_text(json.dumps({'activeCommit':'a'*40}))
            (ops/'integrity-baseline.json').write_text(json.dumps({'supervisor':{'files':{
                'verify_database_backup.py':{'sha256':hashlib.sha256(old).hexdigest()}}}}))
            def github(_binary,args):
                if args[:2]==['api','user']:return json.dumps({'login':'fixture'})
                if args==['api','repos/fixture/application']:return json.dumps({'private':True})
                return '{}'
            with patch.object(installer,'run_gh',side_effect=github),patch.object(installer.subprocess,'run'):
                installer.install(root,'fixture/application',automatic=True)
            installed=(ops/'verify_database_backup.py').read_bytes()
            self.assertNotEqual(installed,old)
            tree=ast.parse(installed)
            function=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='verify_backup')
            self.assertIn('columns',[arg.arg for arg in function.args.args])
            worker=(ops/'update_constructor_backend.py').read_text(encoding='utf-8')
            self.assertIn('columns=columns',worker)
            baseline=json.loads((ops/'integrity-baseline.json').read_text(encoding='utf-8'))
            self.assertEqual(baseline['supervisor']['files']['verify_database_backup.py']['sha256'],hashlib.sha256(installed).hexdigest())
            backups=list(ops.glob('agent-before-*/verify_database_backup.py'))
            self.assertEqual(len(backups),1)
            self.assertEqual(backups[0].read_bytes(),old)


if __name__=='__main__':unittest.main()
