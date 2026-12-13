import unittest
import socket
import json
from pathlib import Path
import tempfile
from unittest.mock import patch
from vm_candidate_child import allowed_connection,validate_database,internal_socketpair
from vm_candidate_rehearsal import complete_state_snapshot


class IsolationTests(unittest.TestCase):
    def test_incomplete_backup_is_preserved_and_replaced_by_a_fresh_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve();old=root/'old';old.mkdir()
            original='{"schema":1,"files":{}}';(old/'private-manifest.json').write_text(original)
            cfg={'root':str(root),'stateBackup':str(old),'dependencySource':'synthetic-source'}
            with patch('backup_application_state.backup',return_value={'backupDirectory':str(root/'fresh')}) as create:
                updated,result=complete_state_snapshot(cfg,lambda phase:None)
            self.assertEqual(updated['stateBackup'],str(root/'fresh'))
            self.assertEqual(cfg['stateBackup'],str(old))
            self.assertEqual((old/'private-manifest.json').read_text(),original)
            create.assert_called_once()

    def test_complete_source_backup_does_not_trigger_another_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve();state=root/'state';state.mkdir()
            (state/'private-manifest.json').write_text(json.dumps({'sourceBackupSchema':2,'files':{}}))
            cfg={'root':str(root),'stateBackup':str(state)}
            with patch('backup_application_state.backup') as create:
                _,result=complete_state_snapshot(cfg,lambda phase:None)
            self.assertIsNone(result);create.assert_not_called()

    def test_windows_asyncio_self_pipe_works_without_opening_arbitrary_connections(self):
        connect=socket.socket.connect
        with patch.object(socket.socket,'connect',side_effect=OSError('guarded')):
            left,right=internal_socketpair(connect)
            try:right.sendall(b'x');self.assertEqual(left.recv(1),b'x')
            finally:left.close();right.close()

    def test_socket_connections_require_the_exact_loopback_database_port(self):
        self.assertTrue(allowed_connection(('127.0.0.1',65439),65439))
        for address in (('example.com',65439),('192.0.2.1',65439),('127.0.0.1',5432),('localhost',65439)):
            self.assertFalse(allowed_connection(address,65439))

    def test_native_postgres_connection_cannot_bypass_socket_guard(self):
        good={'host':'127.0.0.1','port':65439,'database':'rehearsal'}
        validate_database((),good,65439)
        for key,value in (('host','192.0.2.1'),('port',5432),('database','novotent_xslx')):
            with self.assertRaises(OSError):validate_database((),{**good,key:value},65439)
        with self.assertRaises(OSError):validate_database((),{**good,'hostaddr':'192.0.2.1'},65439)
        with self.assertRaises(OSError):validate_database(('arbitrary-dsn',),{},65439)


if __name__=='__main__':unittest.main(verbosity=2)
