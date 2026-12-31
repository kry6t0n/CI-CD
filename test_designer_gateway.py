from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest

from designer_delivery import atomic_json
from designer_runtime import free_port, http


@unittest.skipUnless(shutil.which('node'), 'Node.js required')
class GatewayTests(unittest.TestCase):
    def test_proxy_switch_pause_authentication_and_restart_recovery(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = json.dumps({'upstream': self.server.server_port}).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                self.do_GET()

        servers = [ThreadingHTTPServer(('127.0.0.1', 0), Handler) for _ in range(2)]
        for server in servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        process = None
        try:
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                port, control = free_port(), free_port()
                while control == port:
                    control = free_port()
                atomic_json(root / 'gateway.json', {'port': port, 'controlPort': control, 'key': 'synthetic-key'})
                atomic_json(root / 'active.json', {'commit': 'first', 'port': servers[0].server_port})
                for recovering in (False, True):
                    if recovering:
                        atomic_json(root / 'journal.json', {'status': 'switching'})
                    process = subprocess.Popen(['node', str(Path(__file__).with_name('designer_gateway.cjs')), str(root)],
                                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                    deadline = time.monotonic() + 10
                    while True:
                        try:
                            if http(port, '/__release', timeout=1)[0] == 200:
                                break
                        except OSError:
                            pass
                        if process.poll() is not None or time.monotonic() > deadline:
                            process.kill()
                            _, error = process.communicate(timeout=10)
                            raise AssertionError('Gateway failed to start (recovery=' + str(recovering) + '): ' + error.decode(errors='replace'))
                        time.sleep(.05)
                    self.assertEqual(http(control, '/status', key='wrong')[0], 403)
                    self.assertEqual(http(control, '/status', key='synthetic-key')[1]['paused'], recovering)
                    http(control, '/pause', {}, key='synthetic-key')
                    self.assertEqual(http(port, '/', {'write': True})[0], 503)
                    self.assertEqual(http(port, '/')[0], 200)
                    atomic_json(root / 'active.json', {'commit': 'second', 'port': servers[1].server_port})
                    self.assertEqual(http(port, '/')[1]['upstream'], servers[1].server_port)
                    http(control, '/resume', {}, key='synthetic-key')
                    self.assertEqual(http(port, '/', {'write': True})[0], 200)
                    process.terminate()
                    process.communicate(timeout=10)
                    process = None
        finally:
            if process:
                process.kill()
                process.communicate(timeout=10)
            for server in servers:
                server.shutdown()
                server.server_close()


if __name__ == '__main__':
    unittest.main()
