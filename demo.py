"""Run a complete disposable demo; retain a JSON result, never connect to a VM."""
import json
import argparse
from pathlib import Path
import tempfile
from deploykit import Pilot
from pilot_fixture import fixture

parser = argparse.ArgumentParser()
parser.add_argument('--all-projects', action='store_true', help='Exercise isolated HTTP fixtures for all three project profiles')
args = parser.parse_args()
projects = json.loads(Path(__file__).with_name('projects.json').read_text(encoding='utf-8'))['projects'] if args.all_projects else [{'id':'generic'}]
results = []
for project in projects:
    for failure in (None, 'candidate_check', 'post_check', 'rollback'):
        with tempfile.TemporaryDirectory(prefix='deploykit-demo-') as folder, fixture(folder, failure) as state:
            root = Path(folder).resolve()
            config = json.loads((root / 'project.json').read_text())
            config['project'] = project['id']
            from deploykit import write_json
            write_json(root / 'project.json', config)
            result = Pilot(root).deploy(root / 'incoming/good')
            expected = {None:'success', 'candidate_check':'rejected', 'post_check':'rolled_back', 'rollback':'recovery_required'}[failure]
            assert result['status'] == expected, result
            assert state['notifications'][0]['project'] == project['id']
            preserved = (root / 'data/orders.txt').read_text() == 'orders must survive rollback'
            assert preserved
            results.append({'project': project['id'], 'fixture_only': True,
                            'scenario': failure or 'healthy', 'status': result['status'],
                            'active': 'old' if state['active'] == 'old' else 'new',
                            'data_preserved': preserved, 'notification': state['notifications'][0]['status']})
Path('demo-results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps(results, ensure_ascii=False, indent=2))
