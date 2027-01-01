import base64
from pathlib import Path
import tempfile
import unittest
import json
from unittest.mock import Mock, patch

from designer_update import FILES, STORAGE_CACHE_IDS, cleanup_reviewed_cache, update_tools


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
    def test_storage_receipt_prevents_repeating_cleanup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'storage-cleanup-reviewed-v1.json').write_text('{"status":"done"}')
            with patch('designer_update.subprocess.check_output') as command:
                self.assertEqual(cleanup_reviewed_cache(root), {'status': 'done'})
                command.assert_not_called()

    def test_shared_cache_is_never_pruned(self):
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Mock()
            runtime.busy.return_value = False
            runtime.settings = {'mounts': {}}
            def command(args, **kwargs):
                if 'du' in args:
                    return json.dumps({'ID': STORAGE_CACHE_IDS[0], 'Shared': True,
                                       'Reclaimable': True})
                return 'image-a\n'
            with patch('designer_runtime.Runtime', return_value=runtime), \
                    patch('designer_runtime.drift', return_value=[]), \
                    patch('designer_admin.persistent_summary', return_value={'config': {'sha256': 'same'}}), \
                    patch('designer_update.subprocess.check_output', side_effect=command) as calls:
                with self.assertRaisesRegex(ValueError, 'shared or in use'):
                    cleanup_reviewed_cache(Path(temporary))
                self.assertFalse(any('prune' in call.args[0] for call in calls.call_args_list))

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
