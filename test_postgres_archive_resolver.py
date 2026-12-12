import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


@unittest.skipUnless(os.name=='nt','Windows PowerShell resolver check')
class ArchiveResolverTests(unittest.TestCase):
    def test_retired_catalog_version_and_ambiguous_downloads(self):
        with tempfile.TemporaryDirectory() as folder:
            script=Path(folder)/'check.ps1'
            script.write_text('''param($Module)
$ErrorActionPreference='Stop'
. $Module
$prefix='https://get.enterprisedb.com/postgresql/postgresql-'
$current=$prefix+'15.20-4-windows-x64-binaries.zip'
$legacy=Get-PostgresArchiveUrl -Major 13 -CatalogHtml $current
if($legacy -ne ($prefix+'13.23-1-windows-x64-binaries.zip')){throw 'Wrong legacy client selected'}
if((Get-PostgresArchiveUrl -Major 15 -CatalogHtml ($current+' '+$current)) -ne $current){throw 'Duplicate links should resolve once'}
$rejected=$false
try {Get-PostgresArchiveUrl -Major 14 -CatalogHtml $current}catch{$rejected=$true}
if(-not $rejected){throw 'Missing major must not select a newer client'}
$rejected=$false
try {Get-PostgresArchiveUrl -Major 15 -CatalogHtml ($current+' '+$prefix+'15.19-1-windows-x64-binaries.zip')}catch{$rejected=$true}
if(-not $rejected){throw 'Ambiguous catalog should require review'}
''',encoding='utf-8')
            result=subprocess.run([shutil.which('powershell.exe'),'-NoProfile','-File',str(script),
                str(Path(__file__).with_name('PostgresArchiveResolver.ps1'))],capture_output=True,text=True,timeout=20)
            self.assertEqual(result.returncode,0,result.stderr)
