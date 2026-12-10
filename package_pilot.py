"""Package only reviewed source files; never include host configuration or logs."""
import hashlib
import argparse
from pathlib import Path
import shutil
import zipfile

root = Path(__file__).resolve().parent
parser = argparse.ArgumentParser()
parser.add_argument('--mirror', type=Path)
parser.add_argument('--output', type=Path, default=root.parent / 'deployment-pilot-0.1.0.zip')
args = parser.parse_args()
files = ['deploykit.py','pilot_fixture.py','postgres_fixture.py','test_deploykit.py','test_postgres.py',
         'demo.py','projects.json','README.md','TEST_REPORT.md','test-windows.ps1','test-linux.sh',
         '.gitignore','.github/workflows/pilot-tests.yml','package_pilot.py']
mirror = args.mirror
archive = args.output
archive.parent.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as output:
    for name in files:
        source = root / name
        if mirror:
            target = mirror / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.resolve() != source.resolve():
                shutil.copy2(source, target)
        output.write(source, 'deployment-pilot/' + name)
with zipfile.ZipFile(archive) as check:
    assert check.testzip() is None
digest = hashlib.sha256(archive.read_bytes()).hexdigest()
archive.with_suffix('.zip.sha256').write_text(digest + '  ' + archive.name + '\n', encoding='ascii')
print(archive)
print('SHA256', digest)
