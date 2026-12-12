"""Exercise native .NET ZIP seeking against a synthetic local HTTP range server."""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
import zipfile


@unittest.skipUnless(os.name=='nt','Windows .NET range downloader check')
class HttpArchiveTests(unittest.TestCase):
    def test_only_selected_zip_ranges_are_downloaded(self):
        stream=BytesIO()
        with zipfile.ZipFile(stream,'w',zipfile.ZIP_STORED) as archive:
            archive.writestr('client.exe',b'synthetic-client-only')
            archive.writestr('unused-server.bin',b'x'*(8*1024*1024))
        data=stream.getvalue();served=[];heads=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_HEAD(self):
                heads.append(True)
                if len(heads)==1:self.send_error(503);return
                self.send_response(200);self.send_header('Content-Length',str(len(data)));self.send_header('ETag','"synthetic-v1"');self.end_headers()
            def do_GET(self):
                self.assert_etag=self.headers.get('If-Match')=='"synthetic-v1"'
                if not self.assert_etag:self.send_error(412);return
                start,end=map(int,self.headers['Range'][6:].split('-'))
                payload=data[start:end+1];served.append(len(payload))
                self.send_response(206);self.send_header('Content-Length',str(len(payload)))
                self.send_header('Content-Range',f'bytes {start}-{end}/{len(data)}');self.end_headers();self.wfile.write(payload)
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            with tempfile.TemporaryDirectory() as folder:
                root=Path(folder);script=root/'test.ps1';output=root/'client.exe'
                script.write_text('''param($Source,$Url,$Target)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.IO.Compression.FileSystem
Add-Type -AssemblyName System.IO.Compression
Add-Type -IgnoreWarnings -Path $Source
$remote=[Novotent.HttpArchiveStream]::new($Url,$true)
try {
  $zip=[IO.Compression.ZipArchive]::new($remote,[IO.Compression.ZipArchiveMode]::Read,$true)
  try {[IO.Compression.ZipFileExtensions]::ExtractToFile($zip.GetEntry('client.exe'),$Target)}finally{$zip.Dispose()}
}finally{$remote.Dispose()}
''',encoding='utf-8')
                result=subprocess.run([shutil.which('powershell.exe'),'-NoProfile','-File',str(script),
                    str(Path(__file__).with_name('HttpArchiveStream.cs')),f'http://127.0.0.1:{server.server_port}/archive.zip',str(output)],
                    capture_output=True,text=True,timeout=45)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertEqual(output.read_bytes(),b'synthetic-client-only')
                self.assertEqual(len(heads),2,'Transient archive-index failure should be retried')
                self.assertLess(sum(served),len(data)//2,'Unused server payload should not be downloaded')
        finally:server.shutdown();server.server_close();thread.join(timeout=5)
