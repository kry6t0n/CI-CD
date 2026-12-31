import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from designer_runtime import http, Runtime


class RuntimeTests(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
