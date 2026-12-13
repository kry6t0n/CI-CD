import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from backup_application_state import backup,inventory,stable_copy


class ApplicationStateTests(unittest.TestCase):
    def test_live_wal_chat_settings_attachments_and_code_are_restored_privately(self):
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder).resolve();project=base/'application';root=base/'backups';root.mkdir()
            for name in ('backend','scripts','.calc-audit','tzv5_files'):(project/name).mkdir(parents=True)
            (project/'backend/app.py').write_text('# synthetic application')
            (project/'package.json').write_text('{}')
            (project/'.env').write_text('AUTH_SESSION_SECRET=synthetic-settings-secret\n')
            (project/'.env_global').write_text('EXAMPLE=synthetic-settings\n')
            (project/'.calc-audit/windows-session-secret').write_text('synthetic-session-secret')
            (project/'tzv5_files/drawing.pdf').write_bytes(b'synthetic-attachment')
            (project/'tzv5_files/anything.db').write_bytes(b'attachment-not-sqlite')
            source=sqlite3.connect(project/'.calc-audit/dev-chats.sqlite3')
            try:
                source.execute('PRAGMA journal_mode=WAL');source.execute('CREATE TABLE messages(body text)')
                source.execute("INSERT INTO messages VALUES('synthetic-chat-message')");source.commit()
                report=backup(project,root)
                self.assertEqual(report['chatDatabasesVerified'],1)
                self.assertEqual(report['attachmentFilesVerified'],2)
                self.assertFalse(report['coordinatedWithPostgresSnapshot'])
                restored=Path(report['backupDirectory'])/'restore-rehearsal'
                with closing(sqlite3.connect(restored/'chats/.calc-audit/dev-chats.sqlite3')) as db:
                    self.assertEqual(db.execute('SELECT body FROM messages').fetchone(),('synthetic-chat-message',))
                self.assertEqual((restored/'settings/.env').read_bytes(),(project/'.env').read_bytes())
                self.assertEqual(source.execute('SELECT COUNT(*) FROM messages').fetchone(),(1,))
                self.assertNotIn('synthetic-chat-message',json.dumps(report))
                self.assertNotIn('synthetic-settings-secret',json.dumps(report))
            finally:source.close()

    def test_backup_inside_application_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve();nested=root/'backup';nested.mkdir()
            with self.assertRaises(ValueError):backup(root,nested)

    def test_changed_file_is_rejected(self):
        import shutil
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'source';source.write_bytes(b'before')
            original=shutil.copyfile
            def changed(src,dst):
                result=original(src,dst);source.write_bytes(b'after');return result
            with patch('backup_application_state.shutil.copyfile',side_effect=changed):
                with self.assertRaises(ValueError):stable_copy(source,root/'copy')


if __name__=='__main__':unittest.main(verbosity=2)
