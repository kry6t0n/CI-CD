import base64
from pathlib import Path
import tempfile
import unittest

from designer_update import FILES, update_tools


class ToolsGitHub:
    repository = 'kry6t0n/CI-CD'
    actor = 'kry6t0n'
    broken = False

    def api(self, route):
        if route.startswith('git/ref/'):
            return {'object': {'sha': 'a' * 40}}
        if route.startswith('commits/'):
            return {'committer': {'login': self.actor}}
        source = b'invalid syntax !' if self.broken and 'designer_admin.py?' in route else b'version = 2\n'
        return {'type': 'file', 'encoding': 'base64', 'content': base64.b64encode(source).decode()}


class ToolUpdateTests(unittest.TestCase):
    def test_fixed_files_only_and_every_file_is_checked_before_install(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / 'delivery.json').write_text('{}')
            tools = root / 'tools'
            tools.mkdir()
            for name in FILES:
                (tools / name).write_bytes(b'version = 1\n')
            github = ToolsGitHub()
            github.actor = 'unknown'
            with self.assertRaises(ValueError):
                update_tools(root, tools, github)
            github.actor, github.broken = 'kry6t0n', True
            with self.assertRaises(SyntaxError):
                update_tools(root, tools, github)
            self.assertTrue(all((tools / name).read_bytes() == b'version = 1\n' for name in FILES))
            github.broken = False
            self.assertEqual(update_tools(root, tools, github)['status'], 'tools-updated')
            self.assertTrue(all((tools / name).read_bytes() == b'version = 2\n' for name in FILES))


if __name__ == '__main__':
    unittest.main()
