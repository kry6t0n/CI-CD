"""Monitoring must survive a human admin password change without new sessions."""
import hashlib
import hmac
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import production_watchdog as watcher


class ServiceHealthTests(unittest.TestCase):
    def test_new_account_release_uses_scoped_signed_proof_without_admin_password(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'backend').mkdir()
            (root/'backend/app.py').write_text('def operations_health(): pass')
            secret='test-service-monitor-secret-32-bytes'
            (root/'.env').write_text('AUTH_SESSION_SECRET='+secret)
            calls=[]
            def call(port,path,data=None,token=None,timeout=None):
                calls.append(path)
                if path=='/__release':return 200,{'commit':'test-commit'},{}
                self.assertIsNone(data)
                self.assertEqual(path,'/__backend/api/hangar-chat/rooms?operations_health=1')
                unsigned,signature=token.rsplit('.',1)
                self.assertEqual(hmac.new(secret.encode(),unsigned.encode(),hashlib.sha256).hexdigest(),signature)
                return 200,{'status':'healthy'},{}
            with patch.object(watcher,'call',side_effect=call):
                self.assertTrue(watcher.health('test-commit',startup=True,runtime=root))
            self.assertEqual(len(calls),2)
            self.assertFalse((root/'deploy-cicd/health-auth.json').exists())

    def test_failed_service_proof_never_falls_back_to_a_human_login(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'backend').mkdir()
            (root/'backend/app.py').write_text('def operations_health(): pass')
            with patch.object(watcher,'settings',return_value={'AUTH_SESSION_SECRET':'x'*32}),patch.object(watcher,'call',side_effect=[(200,{'commit':'c'},{}),(401,{}, {})]) as call:
                self.assertFalse(watcher.health('c',runtime=root))
                self.assertEqual(call.call_count,2)

    def test_generated_windows_session_secret_is_used_when_env_has_no_key(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'backend').mkdir();(root/'.calc-audit').mkdir()
            (root/'backend/app.py').write_text('def operations_health(): pass')
            secret='generated-local-test-key-32bytes-long'
            (root/'.calc-audit/windows-session-secret').write_text(secret+'\n',encoding='utf-8')
            def call(port,path,data=None,token=None,timeout=None):
                if path=='/__release':return 200,{'commit':'c'},{}
                unsigned,signature=token.rsplit('.',1)
                self.assertEqual(hmac.new(secret.encode(),unsigned.encode(),hashlib.sha256).hexdigest(),signature)
                return 200,{'status':'healthy'},{}
            with patch.object(watcher,'settings',return_value={}),patch.object(watcher,'call',side_effect=call):
                self.assertTrue(watcher.health('c',startup=True,runtime=root))

    def test_older_release_keeps_existing_monitor_during_transition(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'deploy-cicd').mkdir()
            (root/'deploy-cicd/health-auth.json').write_text(json.dumps({'password':'synthetic-old-password'}))
            with patch.object(watcher,'call',side_effect=[(200,{'commit':'c'},{}),(200,{'success':True,'user':{'access_token':'synthetic'}},{}),(200,{}, {})]):
                self.assertTrue(watcher.health('c',runtime=root))
