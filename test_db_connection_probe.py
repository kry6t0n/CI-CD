import json
import sys
import unittest
from unittest.mock import MagicMock,patch
from db_connection_probe import diagnose


class ConnectionProbeTests(unittest.TestCase):
    def setUp(self):
        self.values={p+'_'+k:v for p in ('DB_PRIMARY','DB_BACKUP') for k,v in
            {'HOST':'192.0.2.10','PORT':'5432','NAME':'novotent_xslx','USER':'synthetic','PASSWORD':'must-not-appear'}.items()}
        self.values['DB_BACKUP_HOST']='192.0.2.11'
        self.dotenv=MagicMock();self.dotenv.dotenv_values.return_value=self.values
        self.client=MagicMock()
        self.cursor=self.client.connect.return_value.cursor.return_value.__enter__.return_value
        self.cursor.fetchone.return_value=(130020,'on')

    def test_network_failure_distinguished_from_readonly_database_success(self):
        def connect(address,timeout):
            if address[0]=='192.0.2.11':raise TimeoutError()
            if address[0]=='192.0.2.12':raise ConnectionRefusedError()
            return MagicMock()
        with patch.dict(sys.modules,{'dotenv':self.dotenv,'psycopg2':self.client}),patch('db_connection_probe.socket.create_connection',side_effect=connect):
            report=diagnose('synthetic',[{'host':'192.0.2.12','port':5432}])
        self.assertEqual(report['connections'][0]['database'],'connected')
        self.assertEqual(report['connections'][1]['tcp'],'timeout')
        self.assertEqual(report['additionalEndpoints'][0]['tcp'],'refused')
        self.assertFalse(report['databaseModified']);self.assertEqual(self.client.connect.call_count,1)
        self.assertIn('default_transaction_read_only=on',self.client.connect.call_args.kwargs['options'])
        self.assertTrue(self.cursor.execute.call_args.args[0].startswith('SELECT '))
        self.assertEqual(self.client.connect.return_value.close.call_count,1)
        self.assertNotIn('must-not-appear',json.dumps(report))

    def test_authentication_error_does_not_export_raw_error_or_password(self):
        self.client.connect.side_effect=RuntimeError('password authentication failed for user private-name must-not-appear')
        with patch.dict(sys.modules,{'dotenv':self.dotenv,'psycopg2':self.client}),patch('db_connection_probe.tcp_probe',return_value='open'):
            report=diagnose('synthetic')
        self.assertEqual(report['connections'][0]['reason'],'password-authentication-failed')
        self.assertNotIn('private-name',json.dumps(report));self.assertNotIn('must-not-appear',json.dumps(report))

    def test_nonproduction_identity_is_rejected_without_network(self):
        self.values['DB_PRIMARY_NAME']='other';self.values['DB_BACKUP_NAME']='other'
        with patch.dict(sys.modules,{'dotenv':self.dotenv,'psycopg2':self.client}),patch('db_connection_probe.tcp_probe') as network:
            report=diagnose('synthetic')
        network.assert_not_called();self.client.connect.assert_not_called()
        self.assertTrue(all(row['reason']=='configuration-invalid' for row in report['connections']))
