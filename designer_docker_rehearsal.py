"""Exercise the actual Linux web image using isolated data and a loopback gateway.

No existing container, Compose project, production directory or GPU is used.
"""
import argparse
import base64
import http.client
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import shutil
import struct
import threading
import time
from uuid import uuid4

from deploykit import Pilot, tree_digest, write_json
from designer_release import docker, load
from real_projects import ROOT, RealProject, free_port, request


class DockerProcess:
    def __init__(self, identity):
        self.identity = identity

    def poll(self):
        return None if docker('inspect', '--format', '{{.State.Running}}', self.identity) == 'true' else 1


class DockerDesigner(RealProject):
    def __init__(self, artifact):
        self.artifact = Path(artifact).resolve()
        self.meta = load(self.artifact)
        self.network = 'designer-test-' + uuid4().hex
        self.ingress = 'designer-ingress-' + uuid4().hex
        self.owned = []
        self.request_lock = threading.RLock()
        docker('network', 'create', '--internal', '--label', 'deploykit.test=true', self.network)
        try:
            docker('network', 'create', '--label', 'deploykit.test=true', self.ingress)
            super().__init__('designer', ROOT.parent)
        except BaseException:
            self.close()
            raise

    def prepare(self):
        for location in ('releases/old', 'incoming/new'):
            shutil.copytree(self.artifact, self.root / location, dirs_exist_ok=True)
        data = self.root / 'data'
        for folder in ('config', 'src-config', 'enhancements', 'backups'):
            (data / folder).mkdir()
        container = docker('create', '--label', 'deploykit.test=true', self.meta['image'])
        self.owned.append(container)
        docker('cp', container + ':/app/src/config/.', data / 'src-config')
        write_json(data / 'config/custom-camera-views.json', {})
        write_json(data / 'src-config/template-submissions.json', [])
        write_json(data / 'enhancements/synthetic-marker.json', {'preserve': True})
        write_json(data / 'backups/synthetic-marker.json', {'preserve': True})
        write_json(self.root / 'shared/settings.json', {'environment': 'synthetic-test'})
        self.template_hashes = tree_digest(data / 'src-config')

    def start(self, release, data):
        if release in self.instances and self.instances[release]['process'].poll() is None:
            return
        meta = load(self.root / 'releases' / release)
        port = free_port()
        container_name = 'designer-app-' + uuid4().hex
        args = ['run', '-d', '--name', container_name, '--label', 'deploykit.test=true', '--network', self.network,
                '--security-opt', 'no-new-privileges',
                '--env', 'ENHANCEMENT_DATA_DIR=/app/data/enhancements']
        for name, target in (('config', '/app/config'), ('src-config', '/app/src/config'),
                             ('enhancements', '/app/data/enhancements'), ('backups', '/app/backups')):
            args += ['--mount', f'type=bind,src={Path(data).resolve()/name},dst={target}']
        identity = docker(*args, meta['image'])
        self.owned.append(identity)
        # Internal Docker networks intentionally disable direct published ports.
        # A data-free proxy is attached to both networks. Only its loopback port
        # is published, while the application has no external network interface.
        forwarding = (
            "const h=require('http');h.createServer((q,s)=>{"
            "const r=h.request({hostname:'" + container_name + "',port:3000,path:q.url,method:q.method,headers:q.headers},p=>{"
            "s.writeHead(p.statusCode,p.headers);p.pipe(s)});"
            "r.on('error',()=>{s.writeHead(502);s.end()});q.pipe(r)}).listen(3000,'0.0.0.0')"
        )
        gateway = docker('create', '--label', 'deploykit.test=true', '--network', self.ingress,
                         '-p', f'127.0.0.1:{port}:3000', '--entrypoint', 'node', meta['image'], '-e', forwarding)
        self.owned.append(gateway)
        docker('network', 'connect', self.network, gateway)
        docker('start', gateway)
        self.instances[release] = {'process': DockerProcess(identity), 'gateway': gateway,
                                   'base': 'http://127.0.0.1:' + str(port)}
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                self.health(release)
                return
            except Exception:
                time.sleep(.3)
        raise ValueError('Docker designer did not become ready')

    def stop(self, release):
        instance = self.instances.get(release)
        if instance and instance['process'].poll() is None:
            docker('stop', '--time', '5', instance['gateway'])
            docker('stop', '--time', '10', instance['process'].identity)

    def health(self, release):
        super().health(release)
        status, body, _ = request(self.instances[release]['base'], '/release.json')
        if status != 200 or body.get('commit') != self.meta['commit']:
            raise ValueError('Serving a different release')

    def setup_controller(self):
        super().setup_controller()
        owner = self

        class Gateway(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def forward(self):
                # Drain in-flight writes before the consistent file snapshot.
                with owner.request_lock:
                    if owner.paused and self.command not in ('GET', 'HEAD', 'OPTIONS'):
                        self.rfile.read(int(self.headers.get('Content-Length', 0)))
                        self.send_response(503)
                        self.send_header('Content-Length', '0')
                        self.send_header('Connection', 'close')
                        self.end_headers()
                        return
                    try:
                        active = owner.active
                        connection = http.client.HTTPConnection('127.0.0.1', int(owner.instances[active]['base'].rsplit(':', 1)[1]), timeout=240)
                        body = self.rfile.read(int(self.headers.get('Content-Length', 0))) or None
                        headers = {k: v for k, v in self.headers.items() if k.lower() not in ('host', 'connection', 'content-length')}
                        connection.request(self.command, self.path, body, headers)
                        response = connection.getresponse()
                        content = response.read()
                        self.send_response(response.status)
                        for key, value in response.getheaders():
                            if key.lower() not in ('connection', 'transfer-encoding', 'content-length'):
                                self.send_header(key, value)
                        self.send_header('X-Deployment-Release', active)
                        self.send_header('Content-Length', str(len(content)))
                        self.end_headers()
                        self.wfile.write(content)
                        connection.close()
                    except Exception:
                        self.send_response(502)
                        self.end_headers()

            do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = forward

        self.gateway = self.serve(Gateway)

    def hook(self, name, release, data):
        if name == 'quiesce':
            with self.request_lock:
                self.paused = True
        elif name == 'resume':
            with self.request_lock:
                self.paused = False
        elif name == 'candidate_check' and self.failure == 'candidate_check':
            raise ValueError('Synthetic candidate rejection')
        else:
            super().hook(name, release, data)

    def verify(self, data):
        if tree_digest(data) != tree_digest(self.root / 'data'):
            raise ValueError('Backup differs from paused source')

    def business_check(self):
        super().business_check()
        assert tree_digest(self.root / 'data/src-config') == self.template_hashes
        for path in ('enhancements/synthetic-marker.json', 'backups/synthetic-marker.json'):
            assert json.loads((self.root / 'data' / path).read_text()) == {'preserve': True}

    def close(self):
        if hasattr(self, 'instances'):
            super().close()
        for container in self.owned:
            docker('rm', '--force', container)
        docker('network', 'rm', self.network)
        docker('network', 'rm', self.ingress)


def rehearse(artifact):
    print('Loading verified Linux image into the isolated rehearsal.', flush=True)
    app = DockerDesigner(artifact)
    try:
        print('Starting the actual Next.js application with synthetic data.', flush=True)
        app.start('old', app.root / 'data')
        app.setup_controller()
        app.seed()
        app.business_check()
        print('Rendering a synthetic 3D scene through Chromium.', flush=True)
        code, response, _ = request(app.gateway, '/api/geometry/screenshots', {
            'geometry': {'width': 24, 'length': 60, 'height': 8, 'sidewallHeight': 4},
            'angles': ['front-right'], 'output': {'width': 640, 'height': 480, 'pixelRatio': 1},
            'archive': False}, timeout=240)
        assert code == 200 and response.get('status') == 'success', ('Chromium render', code)
        picture = base64.b64decode(response['screenshots'][0]['url'].split(',', 1)[1], validate=True)
        assert picture[:8] == b'\x89PNG\r\n\x1a\n' and struct.unpack('>II', picture[16:24]) == (640, 480)
        (app.root / 'runs/render.png').write_bytes(picture)
        results = [{'scenario': 'chromium-scene-render', 'status': 'success', 'width': 640, 'height': 480}]
        for failure in (None, 'candidate_check', 'post_check'):
            print('Checking scenario ' + (failure or 'update') + '.', flush=True)
            app.failure = failure
            reads, errors, writes = [], [], []
            done = threading.Event()

            def monitor():
                while not done.is_set():
                    try:
                        status, _, headers = request(app.gateway, app.ready_path())
                        reads.append(headers.get('X-Deployment-Release'))
                        if status != 200:
                            errors.append(status)
                    except Exception:
                        errors.append('connection')
                    done.wait(.1)

            def writer():
                while not done.is_set():
                    try:
                        status, _, _ = request(app.gateway, '/api/camera-views/save', {
                            'viewId': 'front', 'position': {'x': app.camera_x, 'y': 12, 'z': 13},
                            'target': {'x': 0, 'y': 0, 'z': 0},
                            'savedForGeometry': {'width': 24, 'length': 60, 'sidewallHeight': 4}})
                        writes.append(status)
                        if status not in (200, 503):
                            errors.append('write-' + str(status))
                    except Exception as error:
                        errors.append('write-' + type(error).__name__)
                    done.wait(.1)

            watcher = threading.Thread(target=monitor, daemon=True)
            writing = threading.Thread(target=writer, daemon=True)
            watcher.start()
            writing.start()
            try:
                journal = Pilot(app.root).deploy(app.root / 'incoming/new')
            finally:
                done.set()
                watcher.join(timeout=35)
                writing.join(timeout=35)
            expected = {None: 'success', 'candidate_check': 'rejected', 'post_check': 'rolled_back'}[failure]
            assert journal['status'] == expected, journal
            if failure is None:
                assert not errors, errors
                assert 503 in writes, 'The write pause was not exercised'
                app.change_after_switch()
            app.business_check()
            results.append({'scenario': failure or 'update', 'status': journal['status'],
                            'reads': len(reads), 'requestErrors': len(errors),
                            'writesAccepted': writes.count(200), 'writesPaused': writes.count(503),
                            'dataPreserved': True})
        assert [n['status'] for n in app.notifications] == ['success', 'rejected', 'rolled_back']
        restored = Pilot(app.root).restore_snapshot(journal['run'], 'recovery')
        print('Starting an instance from the verified restored backup.', flush=True)
        release = 'restored-' + uuid4().hex
        shutil.copytree(restored / 'release', app.root / 'releases' / release)
        app.start(release, restored / 'data')
        app.active = release
        app.health(release)
        app.business_check()
        results.append({'scenario': 'backup-restore-and-start', 'status': 'success'})
        return {'project': 'designer-web', 'productionModified': False, 'commit': app.meta['commit'], 'results': results}
    except BaseException:
        for identity in app.owned:
            try:
                (app.root / 'runs' / (identity + '.log')).write_text(docker('logs', identity), encoding='utf-8')
            except Exception:
                pass
        raise
    finally:
        app.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--artifact', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    report = rehearse(args.artifact)
    write_json(args.report, report)
    print(json.dumps(report, indent=2))
