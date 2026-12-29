import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from source_release import backend_test_python,frontend_dependencies


class IsolatedDependencyTests(unittest.TestCase):
    def test_node_cache_reuses_install_and_changes_key_with_lockfile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);checkout=root/'checkout';checkout.mkdir()
            (checkout/'package.json').write_text('{}')
            lock=checkout/'package-lock.json';lock.write_text('{"version":1}')
            installs=[]
            def command(args,**kwargs):
                if args[0]=='npm.cmd':
                    installs.append(kwargs['cwd'])
                    cli=kwargs['cwd']/'node_modules/react-scripts/bin/react-scripts.js'
                    cli.parent.mkdir(parents=True);cli.write_text('test-only')
            with patch('source_release.subprocess.run',side_effect=command),patch('source_release.os.name','nt'):
                frontend_dependencies(checkout,{'node':'node'}, {},root)
                frontend_dependencies(checkout,{'node':'node'}, {},root)
                self.assertEqual(len(installs),1)
                lock.write_text('{"version":2}')
                frontend_dependencies(checkout,{'node':'node'}, {},root)
                self.assertEqual(len(installs),2)
                self.assertNotEqual(installs[0],installs[1])

    def test_installs_candidate_requirements_in_temporary_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'backend').mkdir()
            (root/'backend/requirements.txt').write_text('pypdf>=5,<7\n')
            with patch('source_release.subprocess.run') as run:
                python=backend_test_python(root,root,{'python':'production-python'}, {}, root)
            calls=[call.args[0] for call in run.call_args_list]
            self.assertEqual(calls[0][:3],['production-python','-m','venv'])
            self.assertTrue(Path(calls[0][3]).is_relative_to(root/'build-cache/python'))
            self.assertEqual(calls[1][0],str(python))
            self.assertNotEqual(calls[1][0],'production-python')
            self.assertIn('--only-binary=:all:',calls[1])
            self.assertEqual(calls[2],[str(python),'-m','pip','check'])

    def test_cached_environment_reused_only_with_same_requirements(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'backend').mkdir()
            req=root/'backend/requirements.txt';req.write_text('pypdf>=5,<7\n')
            with patch('source_release.subprocess.run'):
                python=backend_test_python(root,root,{'python':'production-python'}, {}, root)
            python.parent.mkdir(parents=True,exist_ok=True);python.write_bytes(b'test-only')
            with patch('source_release.subprocess.run') as run:
                reused=backend_test_python(root,root,{'python':'production-python'}, {}, root)
            self.assertEqual(reused,python)
            self.assertEqual(run.call_count,1)
            self.assertEqual(run.call_args.args[0],[str(python),'-m','pip','check'])
            req.write_text('pypdf>=6,<7\n')
            with patch('source_release.subprocess.run') as run:
                changed=backend_test_python(root,root,{'python':'production-python'}, {}, root)
            self.assertNotEqual(changed,python);self.assertEqual(run.call_count,3)

    def test_rejects_executable_requirement_options_before_starting_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'backend').mkdir()
            (root/'backend/requirements.txt').write_text('--extra-index-url https://example.invalid\n')
            with patch('source_release.subprocess.run') as run:
                with self.assertRaises(ValueError):
                    backend_test_python(root,root,{'python':'production-python'}, {}, root)
                run.assert_not_called()

    def test_install_failure_stops_preflight(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'backend').mkdir()
            (root/'backend/requirements.txt').write_text('pypdf>=5,<7\n')
            with patch('source_release.subprocess.run',side_effect=subprocess.CalledProcessError(1,'venv')):
                with self.assertRaises(subprocess.CalledProcessError):
                    backend_test_python(root,root,{'python':'production-python'}, {}, root)
