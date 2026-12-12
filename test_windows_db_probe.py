import importlib
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import MagicMock,patch
from windows_db_probe import probe


class ProbeTests(unittest.TestCase):
    def test_metadata_only_and_read_only_connection(self):
        settings={p+'_'+k:v for p in ('DB_PRIMARY','DB_BACKUP') for k,v in
                  {'HOST':'127.0.0.1','PORT':'65438','NAME':'novotent_xslx','USER':'synthetic','PASSWORD':'hidden-test-value'}.items()}
        client=MagicMock();cursor=client.connect.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value=(150020,1000,'on')
        dotenv=MagicMock();dotenv.dotenv_values.return_value=settings
        with patch.dict(sys.modules,{'dotenv':dotenv,'psycopg2':client}):
            result=probe(Path('synthetic'))
        self.assertNotIn('hidden-test-value',str(result))
        self.assertEqual([r['major'] for r in result['databases']],[15,15])
        for call in client.connect.call_args_list:
            self.assertIn('default_transaction_read_only=on',call.kwargs['options'])
        self.assertEqual(cursor.execute.call_count,2)
        self.assertEqual(client.connect.return_value.close.call_count,2)
        self.assertTrue(all(call.args[0].startswith('SELECT ') for call in cursor.execute.call_args_list))

    def test_wrong_database_is_rejected_before_connect(self):
        client=MagicMock();dotenv=MagicMock();dotenv.dotenv_values.return_value={}
        with patch.dict(sys.modules,{'dotenv':dotenv,'psycopg2':client}):result=probe(Path('synthetic'))
        client.connect.assert_not_called()
        self.assertTrue(all(r['errorType']=='ValueError' for r in result['databases']))
