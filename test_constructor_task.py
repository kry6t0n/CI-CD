"""Optional native Windows session test. It never opens business workbooks."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4


@unittest.skipUnless(os.name=='nt' and os.environ.get('RUN_SCHEDULED_WORKER_TEST')=='1', 'Native Excel task test is opt-in')
class InteractiveTaskTests(unittest.TestCase):
    def test_scheduled_task_calculates_saves_and_reopens_its_own_workbook(self):
        source=Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory(dir=source/'.local',prefix='worker-task-') as directory:
            root=Path(directory);ops=root/'operations';ops.mkdir()
            for path in source.glob('*.py'):shutil.copyfile(path,ops/path.name)
            shutil.copyfile(source/'register_constructor_task.ps1',ops/'register_constructor_task.ps1')
            (ops/'config.json').write_text(json.dumps({'root':str(root),'python':sys.executable,'taskName':'NovotentNativeTest-'+uuid4().hex}))
            subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(ops/'register_constructor_task.ps1'),
                            '-OperationsDir',str(ops),'-ProbeDirectory',str(root/'probe'),'-RunLevel','Limited'],check=True,timeout=150,capture_output=True)
            result=json.loads((root/'probe/excel-probe-report.json').read_text(encoding='utf-8'))
            self.assertEqual(result['status'],'excel-background-probe-passed')
