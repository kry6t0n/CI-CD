import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from source_release import backend_test_python


class IsolatedDependencyTests(unittest.TestCase):
    def test_installs_candidate_requirements_in_temporary_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'backend').mkdir()
            (root/'backend/requirements.txt').write_text('pypdf>=5,<7\n')
            with patch('source_release.subprocess.run') as run:
                python=backend_test_python(root,root,{'python':'production-python'}, {}, root)
            calls=[call.args[0] for call in run.call_args_list]
            self.assertEqual(calls[0],['production-python','-m','venv',str(root/'test-venv')])
            self.assertEqual(calls[1][0],str(python))
            self.assertNotEqual(calls[1][0],'production-python')
            self.assertIn('--only-binary=:all:',calls[1])
            self.assertEqual(calls[2],[str(python),'-m','pip','check'])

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
