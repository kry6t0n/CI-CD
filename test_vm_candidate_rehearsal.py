import unittest
import socket
from unittest.mock import patch
from vm_candidate_child import allowed_connection,validate_database,internal_socketpair


class IsolationTests(unittest.TestCase):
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
