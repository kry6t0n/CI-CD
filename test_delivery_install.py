"""The scheduled worker must carry the same Excel gate as the console worker."""
import ast
from pathlib import Path
import unittest


class WorkerPackagingTests(unittest.TestCase):
    def test_native_gate_is_installed_next_to_scheduled_worker(self):
        root=Path(__file__).resolve().parent
        tree=ast.parse((root/'install_delivery_agent.py').read_bytes())
        names=next(ast.literal_eval(n.value) for n in ast.walk(tree) if isinstance(n,ast.Assign)
                   and any(isinstance(t,ast.Name) and t.id=='names' for t in n.targets))
        for name in ('constructor_worker.py','constructor_recovery.py','update_constructor_backend.py',
                     'native_constructor_gate.py','application_rollout.py','operations_retention.py'):
            self.assertIn(name,names)
            self.assertTrue((root/name).is_file())
