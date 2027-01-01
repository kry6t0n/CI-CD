import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from designer_runtime import drift, http, MOUNTS, Runtime, source_baseline


class RuntimeTests(unittest.TestCase):
    def test_retire_preserves_all_existing_backup_directories(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary).resolve()
            (root/'.designer-agent').touch()
            (root/'config.json').write_text('{"environment":"test"}')
            (root/'active.json').write_text('{"container":"active"}')
            (root/'instances').mkdir()
            (root/'backups').mkdir()
            for i in range(4):
                folder=root/'backups'/format(i,'032x')
                folder.mkdir();(folder/'preserve.txt').write_text(str(i))
            runtime=Runtime(root)
            runtime.retire()
            self.assertEqual(len(list((root/'backups').glob('*/preserve.txt'))),4)

    def test_real_http_client_handles_get_and_post(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = b'{"status":"success"}'
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                self.do_GET()

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            for payload in (None, {'test': True}):
                self.assertEqual(http(server.server_port, '/', payload), (200, {'status': 'success'}))
        finally:
            server.shutdown()
            server.server_close()
            worker.join()

    def test_previous_is_saved_before_replacement_can_fail(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / '.designer-agent').touch()
            (root / 'instances').mkdir()
            (root / 'config.json').write_text(json.dumps({'environment': 'test'}))
            old = {'container': 'confirmed', 'release': 'old'}
            (root / 'active.json').write_text(json.dumps(old))
            (root / 'instances/new.json').write_text('{"container":"trial"}')
            runtime = Runtime(root)
            with patch.object(runtime, 'stop'), patch.object(runtime, 'start', side_effect=ValueError('failed start')):
                with self.assertRaises(ValueError):
                    runtime.hook('switch', root / 'new', 'run', root / 'data')
            self.assertEqual(json.loads((root / 'previous.json').read_text()), old)
            self.assertEqual(runtime.active(), old)

    def test_failed_live_candidate_is_unrouted_and_drained_before_removal(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / '.designer-agent').touch()
            (root / 'instances').mkdir()
            (root / 'config.json').write_text(json.dumps({'environment': 'test'}))
            previous = {'container': 'confirmed', 'release': 'old', 'port': 11001}
            current = {'container': 'failed', 'release': 'new', 'port': 11002}
            for name, value in (('active', current), ('previous', previous), ('instances/new', current)):
                (root / (name + '.json')).write_text(json.dumps(value))
            runtime = Runtime(root)
            samples = iter((1, 0))
            def control(action):
                self.assertEqual(runtime.active(), previous)
                return {'upstreams': {'11002': next(samples)}}
            def stop(state):
                self.assertEqual(state, current)
                self.assertEqual(runtime.active(), previous)
            with patch.object(runtime, 'health'), patch.object(runtime, 'control', side_effect=control), \
                    patch.object(runtime, 'stop', side_effect=stop) as removal, patch('designer_runtime.time.sleep'):
                runtime.hook('stop_candidate', root / 'new', 'run', root / 'data')
            removal.assert_called_once()


class DriftTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        (self.root / 'shared').mkdir()
        source = self.root / 'source'
        source.mkdir()
        (source / 'page.tsx').write_text('original')
        (self.root / 'shared/source-baseline.json').write_text(json.dumps(
            source_baseline(source, ['page.tsx'])))
        self.runtime = Mock()
        self.runtime.root = self.root
        self.runtime.settings = {'source': str(source), 'mounts': {
            name: str(self.root / name) for name in MOUNTS}}
        self.runtime.active.return_value = {'container': 'live', 'image': 'pinned-image'}
        self.record = {'Image': 'pinned-image', 'Mounts': [
            {'Destination': target, 'Source': self.runtime.settings['mounts'][name],
             'Type': 'bind', 'RW': True} for name, target in MOUNTS.items()]}
        self.runtime.inspect.return_value = self.record

    @patch('designer_runtime.docker', return_value='A /app/data\nA /app/data/enhancements\nC /app/src\nC /app/src/config')
    def test_verified_mount_directory_creation_is_not_source_drift(self, command):
        self.assertEqual(drift(self.runtime), [])

    @patch('designer_runtime.docker', return_value='C /app/.next\nA /app/.next/cache\nA /app/.next/cache/image.png\nC /app/.next/server/app.js\nA /app/data/unexpected.js')
    def test_cache_activity_does_not_hide_compiled_code_or_unmounted_changes(self, command):
        self.assertEqual(drift(self.runtime), ['/app/.next/server/app.js', '/app/data/unexpected.js'])

    @patch('designer_runtime.docker', return_value='C /app/.next')
    def test_parent_without_cache_activity_remains_drift(self, command):
        self.assertEqual(drift(self.runtime), ['/app/.next'])

    @patch('designer_runtime.docker', return_value='')
    def test_changed_source_and_wrong_or_unexpected_mounts_are_rejected(self, command):
        (Path(self.runtime.settings['source']) / 'page.tsx').write_text('edited')
        self.record['Mounts'][0]['Source'] = str(self.root / 'wrong-config')
        self.record['Mounts'].append({'Destination': '/app/.next/server',
                                     'Source': str(self.root / 'override'), 'Type': 'bind', 'RW': True})
        self.assertEqual(drift(self.runtime), ['mount:config', 'mount:unexpected:/app/.next/server', 'page.tsx'])


if __name__ == '__main__':
    unittest.main()
