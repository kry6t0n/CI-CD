from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
import json
import hashlib
from pathlib import Path
import smtplib
import socketserver
import tempfile
import threading
import unittest
from unittest.mock import patch,MagicMock

from operations_mail import Outbox,deliver,redact,alert_from_report
from operations_integrity import inventory,compare
from production_watchdog import Supervisor
from production_watchdog import health
from production_frontend_patch import apply as patch_frontend
from install_production_operations import install
from production_bootstrap import static_launcher


class OperationsTests(unittest.TestCase):
    def test_generated_workbook_backups_are_ignored_but_live_template_is_monitored(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);modules=root/'backend/modules';modules.mkdir(parents=True)
            (modules/'ktov4b.xlsx').write_bytes(b'live template')
            before=inventory(root)
            (modules/'backups').mkdir();(modules/'backups/ktov4b_backup.xlsx').write_bytes(b'generated copy')
            self.assertEqual(compare(before,inventory(root)),[])
            (modules/'ktov4b.xlsx').write_bytes(b'changed live template')
            self.assertEqual([v['file'] for v in compare(before,inventory(root))],['backend/modules/ktov4b.xlsx'])
    def test_health_uses_signed_session_instead_of_unauthenticated_healthz(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'deploy-cicd').mkdir();(root/'deploy-cicd/health-auth.json').write_text(json.dumps({'password':'synthetic'}))
            responses=[(200,{'commit':'fixture'},{}),(200,{'success':True,'user':{'access_token':'signed-test'}},{}),(200,{}, {})]
            with patch('production_watchdog.call',side_effect=responses) as request:
                self.assertTrue(health('fixture',runtime=root))
                self.assertEqual(request.call_args.kwargs['token'],'signed-test')
                self.assertNotIn('/healthz',str(request.call_args_list))
    def test_frontend_health_failure_restores_original_pointer(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);runtime=root/'runtime';control=runtime/'deploy-cicd';control.mkdir(parents=True)
            (root/'operations').mkdir();kit=root/'kit';(kit/'frontend-build').mkdir(parents=True)
            (kit/'frontend-build/index.html').write_text('new build')
            before={'commit':'1'*40,'build':str(root/'old-build'),'backendPort':987}
            (control/'frontend.json').write_text(json.dumps(before))
            (kit/'frontend-patch.json').write_text(json.dumps({'commit':'2'*40,'unchangedFiles':{},'buildFiles':{'index.html':hashlib.sha256(b'new build').hexdigest()}}))
            with patch('production_frontend_patch.call',return_value=(503,{},{})):
                with self.assertRaises(ValueError):patch_frontend(root,kit,{'activeRuntime':str(runtime)})
            self.assertEqual(json.loads((control/'frontend.json').read_text()),before)

    def test_background_excel_failure_does_not_stop_or_replace_running_application(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);kit=root/'kit';kit.mkdir();source=root/'source';source.mkdir()
            staged=root/'staged';application=staged/'application';(application/'scripts').mkdir(parents=True)
            work=root/'production-fixture';runtime=work/'candidate';(runtime/'scripts').mkdir(parents=True)
            (runtime/'deploy-cicd').mkdir();(work/'previous').mkdir();(work/'.production-bootstrap-only').write_text('fixture')
            spawn="spawn(process.execPath, [path.join(root, 'node_modules', 'react-scripts', 'bin', 'react-scripts.js'), 'start'], { cwd: root, env, stdio: 'inherit' })"
            launcher="const python = 'fixture';\nspawn(python, ['app.py'], {});\n"+spawn
            (application/'scripts/start-vm-prod-data.js').write_text(launcher)
            (runtime/'scripts/start-vm-prod-data.js').write_text(launcher)
            (runtime/'scripts/start-production-static.js').write_text(static_launcher(launcher))
            for name,relative in (('novotent_gateway.cjs','deploy-cicd/novotent_gateway.cjs'),('production_backend_entry.py','deploy-cicd/backend_entry.py')):
                data=Path(__file__).with_name(name).read_bytes();(kit/name).write_bytes(data);(runtime/relative).write_bytes(data)
            active={'status':'production-updated','activeCommit':'1'*40,'activeRuntime':str(runtime),'workspace':str(work)}
            (root/'active-production.json').write_text(json.dumps(active));(kit/'verified-production-report.json').write_text(json.dumps(active))
            (staged/'release-manifest.json').write_text(json.dumps({'commit':'1'*40,'files':{'scripts/start-vm-prod-data.js':hashlib.sha256((runtime/'scripts/start-vm-prod-data.js').read_bytes()).hexdigest()}}))
            (kit/'operations-install-config.json').write_text(json.dumps({'root':str(root),'source':str(source),'stagedRelease':str(staged),'recipient':'receiver@example.test'}))
            files={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in kit.iterdir()}
            (kit/'operations-kit-manifest.json').write_text(json.dumps({'files':files}))
            def command(arguments,**kw):
                if 'discover_update_reports.ps1' in str(arguments):return MagicMock(stdout='[]')
                (root/'operations/task-install-report.json').write_text(json.dumps({'status':'task-install-blocked','excelProbe':{'status':'excel-background-probe-failed'}}))
                return MagicMock(returncode=0)
            with patch('install_production_operations.subprocess.run',side_effect=command),patch('install_production_operations.shutil.which',return_value='node'),patch('operations_mail.deliver',side_effect=OSError):
                install(kit)
            report=json.loads((kit/'operations-install-report.json').read_text())
            self.assertEqual(report['status'],'operations-install-blocked')
            self.assertFalse(report['productionProcessesStopped']);self.assertFalse(report['productionDataModified'])
            self.assertEqual(json.loads((root/'active-production.json').read_text()),active)
            self.assertEqual((runtime/'scripts/start-production-static.js').read_text(),static_launcher(launcher))

    def test_file_changes_additions_deletions_exclude_business_data_and_redact_secrets(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'src').mkdir();(root/'tzv5_files').mkdir()
            file=root/'src/test.js';file.write_text('const price = 1;\nconst password="private-before";')
            (root/'.env').write_text('SMTP_PASSWORD=never-mail-this')
            before=inventory(root)
            file.write_text('const price = 2;\nconst password="private-after";')
            (root/'tzv5_files/attachment.txt').write_text('business')
            (root/'src/new.js').write_text('new')
            changes=compare(before,inventory(root))
            text=json.dumps(changes,ensure_ascii=False)
            self.assertIn('-const price = 1',text);self.assertIn('+const price = 2',text)
            self.assertNotIn('private-before',text);self.assertNotIn('private-after',text)
            self.assertNotIn('never-mail-this',text);self.assertNotIn('attachment',text)
            file.unlink();self.assertIn('src/test.js',[v['file'] for v in compare(before,inventory(root))])

    def test_outbox_deduplicates_and_retries_failed_delivery(self):
        with tempfile.TemporaryDirectory() as folder:
            queue=Outbox(folder);event=queue.enqueue('update-failed','attempt-1','before A after B')
            self.assertEqual(event,queue.enqueue('update-failed','attempt-1','duplicate'))
            with patch('operations_mail.settings',return_value={}),patch('operations_mail.deliver',side_effect=OSError):
                self.assertEqual(queue.flush(folder,'receiver@example.test')['pending'],1)
            with queue.db() as db:db.execute('UPDATE events SET next=0')
            with patch('operations_mail.settings',return_value={}),patch('operations_mail.deliver') as send:
                self.assertEqual(queue.flush(folder,'receiver@example.test')['sent'],1)
                queue.flush(folder,'receiver@example.test');send.assert_called_once()

    def test_tls_and_recipient_refusal_are_enforced(self):
        cfg={'SMTP_HOST':'127.0.0.1','SMTP_FROM':'sender@example.test','SMTP_USE_TLS':'false'}
        with self.assertRaises(ValueError):deliver(cfg,'receiver@example.test','fixture','rollback','test',1)
        cfg['SMTP_USE_TLS']='true'
        smtp=MagicMock();smtp.__enter__.return_value=smtp;smtp.send_message.return_value={'receiver@example.test':(550,b'refused')}
        with patch('operations_mail.smtplib.SMTP',return_value=smtp):
            with self.assertRaises(RuntimeError):deliver(cfg,'receiver@example.test','fixture','rollback','test',1)
        smtp.starttls.assert_called_once()

    def test_rollback_emits_two_deduplicated_problem_alerts_without_raw_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'operations').mkdir()
            (root/'operations/config.json').write_text('{}')
            value={'status':'production-rolled-back','candidateCommit':'new','previousCommit':'old','reason':'password=never-send'}
            alert_from_report(root,value,'attempt');alert_from_report(root,value,'attempt')
            with Outbox(root/'operations').db() as db:rows=db.execute('SELECT kind,body FROM events').fetchall()
            self.assertEqual({r[0] for r in rows},{'rollback','update-failed'})
            self.assertNotIn('never-send',str(rows));self.assertIn('old',str(rows));self.assertIn('new',str(rows))

    def test_busy_unhealthy_ports_are_not_killed_or_restarted(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);ops=root/'operations';ops.mkdir()
            (root/'active-production.json').write_text(json.dumps({'activeCommit':'fixture','activeRuntime':folder}))
            (ops/'integrity-baseline.json').write_text('{}')
            monitor=Supervisor({'root':folder,'source':folder,'recipient':'receiver@example.test'})
            monitor.unhealthy_since=0
            with patch('production_watchdog.health',return_value=False),patch('production_watchdog.ports_busy',return_value=True),patch.object(monitor,'start') as start,patch.object(monitor.outbox,'flush',return_value={}):
                monitor.tick();start.assert_not_called()

    def test_loopback_smtp_receives_real_mime_message(self):
        captured=[]
        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.wfile.write(b'220 localhost test\r\n');self.wfile.flush()
                while True:
                    line=self.rfile.readline()
                    if not line:return
                    command=line.split(b' ',1)[0].strip().upper()
                    if command==b'DATA':
                        self.wfile.write(b'354 send\r\n');self.wfile.flush();body=[]
                        while True:
                            part=self.rfile.readline()
                            if part==b'.\r\n':break
                            if not part:return
                            body.append(part)
                        captured.append(b''.join(body));self.wfile.write(b'250 accepted\r\n')
                    elif command==b'QUIT':self.wfile.write(b'221 bye\r\n');self.wfile.flush();return
                    else:self.wfile.write(b'250 OK\r\n')
                    self.wfile.flush()
        with socketserver.TCPServer(('127.0.0.1',0),Handler) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            native=smtplib.SMTP
            # Test transport only: the shipped sender requires verified SSL/STARTTLS.
            with patch('operations_mail.smtplib.SMTP_SSL',side_effect=lambda host,port,**kw:native(host,port,timeout=5)):
                deliver({'SMTP_HOST':'127.0.0.1','SMTP_PORT':str(server.server_address[1]),'SMTP_USE_SSL':'true','SMTP_FROM':'sender@example.test','SMTP_PASSWORD':'synthetic-password'},
                        'receiver@example.test','fixture','file-drift','До A, после B. synthetic-password',1)
            server.shutdown();thread.join(timeout=2)
        message=BytesParser(policy=policy.default).parsebytes(captured[0])
        self.assertIn('Вручную изменены',str(message['Subject']));self.assertIn('До A, после B',message.get_content())
        self.assertNotIn('synthetic-password',message.get_content())


if __name__=='__main__':unittest.main(verbosity=2)
