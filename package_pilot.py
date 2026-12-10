"""Package only reviewed source files; never include host configuration or logs."""
import hashlib
import argparse
from pathlib import Path
import zipfile

root = Path(__file__).resolve().parent
parser = argparse.ArgumentParser()
parser.add_argument('--output', type=Path, default=root.parent / 'ci-cd-pilot-0.2.0.zip')
args = parser.parse_args()
files = ['deploykit.py','pilot_fixture.py','postgres_fixture.py','test_deploykit.py','test_postgres.py',
         'demo.py','projects.json','README.md','TEST_REPORT.md','test-windows.ps1','test-linux.sh',
         '.gitignore','.github/workflows/pilot-tests.yml','package_pilot.py','check_public_files.py',
         'real_projects.py','real_runtime.py','REAL_PROJECT_TEST_REPORT.md',
         'release_plan.py','release_rules.json','analyze_project_history.py','test_release_plan.py',
         'HISTORY_UPDATE_STRATEGY.md','Dockerfile.plan-tests','.dockerignore']
archive = args.output
archive.parent.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as output:
    for name in files:
        source = root / name
        output.write(source, 'CI-CD/' + name)
with zipfile.ZipFile(archive) as check:
    assert check.testzip() is None
digest = hashlib.sha256(archive.read_bytes()).hexdigest()
archive.with_suffix('.zip.sha256').write_text(digest + '  ' + archive.name + '\n', encoding='ascii')
print(archive)
print('SHA256', digest)
