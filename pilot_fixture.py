"""Disposable HTTP apps and deployment adapter for testing. Never a real VM adapter."""
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import time

from deploykit import local_request, write_json


class Server(ThreadingHTTPServer):
    daemon_threads = True


@contextlib.contextmanager
def fixture(root, failure=None, offline_notifications=False):
    root = Path(root)
    root.mkdir(exist_ok=True)
    (root / '.deploykit-test-only').write_text('Disposable test workspace', encoding='utf-8')
    for folder in ('data', 'shared', 'releases/old', 'incoming/good'):
        (root / folder).mkdir(parents=True, exist_ok=True)
    (root / 'shared/settings.txt').write_text('synthetic test settings', encoding='utf-8')
    (root / 'data/orders.txt').write_text('orders must survive rollback', encoding='utf-8')
    (root / 'releases/old/app.txt').write_text('old', encoding='utf-8')
    (root / 'incoming/good/app.txt').write_text('new', encoding='utf-8')
    write_json(root / 'current.json', {'release': 'old'})
    state = {'failure': failure, 'active': 'old', 'paused': False, 'events': [], 'notifications': [], 'apps': {}}
    servers = []
    threads = []

    def serve(handler):
        server = Server(('127.0.0.1', 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        server.timeout = 1
        thread.start();servers.append(server);threads.append(thread)
        return 'http://127.0.0.1:' + str(server.server_port)

    def start_app(name):
        class App(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                healthy = not (name != 'old' and (failure == 'candidate_check' or (failure == 'post_check' and state['active'] == name)))
                self.send_response(200 if healthy else 503)
                self.send_header('Content-Type', 'application/json');self.end_headers()
                self.wfile.write(json.dumps({'ready': healthy, 'release': name}).encode())
        state['apps'][name] = serve(App)

    start_app('old')

    class Gateway(BaseHTTPRequestHandler):
        """One stable client URL; route to the selected application instance."""
        def log_message(self, *args):
            pass

        def do_GET(self):
            try:
                result = local_request(state['apps'][state['active']] + '/health')
                status = 200
            except Exception:
                result, status = {'ready': False}, 503
            self.send_response(status)
            self.send_header('Content-Type', 'application/json');self.end_headers()
            self.wfile.write(json.dumps(result).encode())

    state['gateway'] = serve(Gateway)

    class Control(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            code, result = 200, {'accepted': True}
            if self.path == '/notify':
                if offline_notifications:
                    code = 503
                else:
                    state['notifications'].append(value)
            else:
                name = value['hook'];release = Path(value['release']).name
                state['events'].append(name)
                try:
                    if name == 'quiesce':
                        state['paused'] = True
                    if name in ('quiesce', 'export_data', 'verify_backup') and failure == name:
                        raise ValueError('Synthetic backup/quiesce failure')
                    if name == 'start_candidate':
                        if failure == 'start_candidate':
                            raise ValueError('Synthetic start failure')
                        start_app(release)
                    if name in ('candidate_check', 'post_check', 'previous_check'):
                        if name == 'previous_check' and failure == 'rollback':
                            raise ValueError('Synthetic previous app failure')
                        checked = release if name != 'post_check' else state['active']
                        health = local_request(state['apps'][checked] + '/health')
                        if health != {'ready': True, 'release': checked}:
                            raise ValueError('Health identity mismatch')
                    if name == 'switch':
                        state['active'] = release
                        if failure == 'switch':
                            raise ValueError('Synthetic partially completed switch')
                        if failure == 'rollback':
                            raise ValueError('Synthetic switch failure before failed rollback')
                    if name == 'rollback':
                        if failure == 'rollback':
                            raise ValueError('Synthetic rollback failure')
                        state['active'] = 'old'
                    if name == 'resume':
                        state['paused'] = False
                    if name == 'timeout':
                        time.sleep(3)
                except Exception:
                    code, result = 503, {'accepted': False}
            self.send_response(code);self.send_header('Content-Type', 'application/json');self.end_headers()
            try:
                self.wfile.write(json.dumps(result).encode())
            except (BrokenPipeError, ConnectionResetError):
                pass

    control = serve(Control)
    names = ('quiesce', 'export_data', 'verify_backup', 'start_candidate', 'candidate_check', 'switch', 'post_check',
             'resume', 'stop_candidate', 'rollback', 'previous_check')
    config = {'project': 'disposable-demo', 'environment': 'test', 'hook_timeout': 10,
              'control_url': control, 'notification_url': control + '/notify',
              'hooks': {name: [sys.executable, str(Path(__file__).resolve()), name] for name in names}}
    write_json(root / 'project.json', config)
    try:
        yield state
    finally:
        # Stop only servers created by this fixture.
        for server in reversed(servers):
            server.shutdown();server.server_close()
        for thread in threads:
            thread.join(timeout=3)


if __name__ == '__main__':
    root = Path(os.environ['DEPLOY_ROOT'])
    config = json.loads((root / 'project.json').read_text(encoding='utf-8'))
    result = local_request(config['control_url'] + '/hook', json.dumps({
        'hook': sys.argv[1], 'release': os.environ['DEPLOY_RELEASE'],
        'data': os.environ['DEPLOY_DATA']}).encode(), timeout=config.get('control_timeout', 3))
    sys.exit(0 if result.get('accepted') else 1)
