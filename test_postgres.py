"""Opt-in real dump/restore in a portless, networkless disposable PostgreSQL."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from uuid import uuid4

from deploykit import Pilot, write_json
from pilot_fixture import fixture
from postgres_fixture import docker


@unittest.skipUnless(os.environ.get('DEPLOYKIT_POSTGRES_TEST') == '1', 'explicit disposable PostgreSQL test only')
class PostgresBackupTests(unittest.TestCase):
    def test_real_backup_restore_before_switch_and_data_survives_rollback(self):
        container = 'deploykit-pg-test-' + uuid4().hex
        try:
            docker('run', '-d', '--name', container, '--network', 'none', '--label', 'deploykit.test=true',
                   '--tmpfs', '/var/lib/postgresql/data', '-e', 'POSTGRES_USER=pilot', '-e', 'POSTGRES_DB=pilot',
                   '-e', 'POSTGRES_PASSWORD=synthetic-test-only', 'postgres:15', stdout=subprocess.DEVNULL)
            for attempt in range(40):
                # The image first starts a temporary Unix-socket-only server.
                # Wait for final TCP readiness so initialization cannot restart
                # PostgreSQL between this probe and the first SQL statement.
                probe = subprocess.run(['docker', 'exec', container, 'pg_isready', '-h', '127.0.0.1', '-U', 'pilot'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                if probe.returncode == 0:
                    break
                time.sleep(.5)
            else:
                self.fail('Disposable PostgreSQL did not start')
            docker('exec', container, 'psql', '-U', 'pilot', '-d', 'pilot', '-c',
                   "CREATE TABLE orders(id integer, note text); INSERT INTO orders VALUES(1,'synthetic order');", stdout=subprocess.DEVNULL)
            with tempfile.TemporaryDirectory() as folder, fixture(folder, 'post_check'):
                root = Path(folder).resolve()
                config = json.loads((root / 'project.json').read_text())
                config['database_container'] = container
                config['hooks']['export_data'] = [sys.executable, str(Path(__file__).with_name('postgres_fixture.py')), 'export']
                config['hooks']['verify_backup'] = [sys.executable, str(Path(__file__).with_name('postgres_fixture.py')), 'verify']
                config['hook_timeout'] = 60
                write_json(root / 'project.json', config)
                result = Pilot(root).deploy(root / 'incoming/good')
                self.assertEqual(result['status'], 'rolled_back', result)
                self.assertGreater((root / 'backups' / result['run'] / 'data/postgres.dump').stat().st_size, 100)
                for database in ('pilot', 'verify_backup'):
                    value = docker('exec', container, 'psql', '-U', 'pilot', '-d', database, '-Atc', 'SELECT note FROM orders', stdout=subprocess.PIPE)
                    self.assertEqual(value.stdout.strip(), b'synthetic order')
        finally:
            subprocess.run(['docker','rm','-f',container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)


if __name__ == '__main__':
    unittest.main(verbosity=2)
