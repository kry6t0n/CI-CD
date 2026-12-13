import unittest
import tempfile
import types
from pathlib import Path
from unittest.mock import patch,MagicMock
from production_bootstrap import static_launcher,assert_ports_free


class BootstrapTests(unittest.TestCase):
    def test_only_dev_frontend_spawn_is_replaced_and_private_auth_is_not_logged(self):
        spawn="spawn(process.execPath, [path.join(root, 'node_modules', 'react-scripts', 'bin', 'react-scripts.js'), 'start'], { cwd: root, env, stdio: 'inherit' })"
        text="const python = 'fixture';\nspawn(python, ['app.py'], {});\n"+spawn
        changed=static_launcher(text)
        self.assertIn('novotent_gateway.cjs',changed)
        self.assertNotIn("'react-scripts'",changed)
        self.assertIn('health-auth.json',changed)
        self.assertIn('backend_entry.py',changed)
        self.assertNotIn('console.log',changed)

    def test_unknown_launcher_is_rejected(self):
        with self.assertRaises(ValueError):static_launcher('unknown launcher')

    def test_busy_port_is_not_stopped_or_replaced(self):
        sock=MagicMock();sock.__enter__.return_value=sock;sock.connect_ex.return_value=0
        with patch('production_bootstrap.socket.socket',return_value=sock):
            with self.assertRaises(OSError):assert_ports_free()
        sock.connect_ex.assert_called_once_with(('127.0.0.1',3000))

    def test_mutations_are_blocked_until_health_checks_finish(self):
        fake_app=types.ModuleType('app')
        fake_app.app=types.SimpleNamespace(before_request=lambda fn:fn)
        fake_flask=types.ModuleType('flask')
        fake_flask.request=types.SimpleNamespace(path='/api/save',method='POST')
        fake_flask.jsonify=lambda **kw:kw
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'deploy-cicd').mkdir()
            namespace={'__name__':'fixture','__file__':str(root/'deploy-cicd/backend_entry.py')}
            code=Path(__file__).with_name('production_backend_entry.py').read_text(encoding='utf-8')
            with patch.dict('sys.modules',{'app':fake_app,'flask':fake_flask}):
                exec(compile(code,'production_backend_entry.py','exec'),namespace)
            gate=namespace['rollout_gate']
            self.assertEqual(gate()[1],503)
            fake_flask.request.path='/auth/login'
            self.assertIsNone(gate())
            fake_flask.request.path='/api/save'
            (root/'deploy-cicd/ready').write_text('ready')
            self.assertIsNone(gate())


if __name__=='__main__':unittest.main(verbosity=2)
