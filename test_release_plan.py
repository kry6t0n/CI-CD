import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from release_plan import plan


class ReleasePlanTests(unittest.TestCase):
    def test_sales_form_does_not_restart_backend_but_checks_transfer(self):
        result=plan('novotent',['src/pages/HomePage/TZV5.jsx'])
        self.assertEqual(result['components'],['frontend'])
        self.assertIn('department-transfer',result['checks'])

    def test_workbook_requires_native_excel_and_review(self):
        result=plan('novotent',['backend/modules/ktov4d.xlsx'])
        self.assertEqual(result['components'],['backend'])
        self.assertIn('native-excel',result['checks']);self.assertTrue(result['review_required'])

    def test_geometry_frontend_does_not_schedule_backend_restart(self):
        result=plan('novotent',['src/pages/HomePage/constructorGeometry.js'])
        self.assertEqual(result['components'],['frontend'])
        self.assertIn('native-excel',result['checks'])

    def test_designer_scene_is_part_of_web_not_gpu_service(self):
        result=plan('designer',['src/components/scene/Scene3DPure.tsx'])
        self.assertEqual(result['components'],['web'])
        self.assertFalse(result['model_services_potentially_affected'])
        self.assertIn('geometry-preview',result['checks'])

    def test_next_route_named_test_is_not_ignored_as_a_unit_test(self):
        result=plan('designer',['src/app/test/page.tsx'])
        self.assertEqual(result['components'],['web'])

    def test_designer_api_job_change_checks_worker_contract_without_restart(self):
        result=plan('designer',['src/app/api/enhancements/route.ts'])
        self.assertEqual(result['components'],['web'])
        self.assertIn('image-worker-contract',result['checks'])

    def test_designer_worker_change_requires_gpu_readiness(self):
        result=plan('designer',['gpu/image-worker/app.py'])
        self.assertEqual(result['components'],['image-worker'])
        self.assertIn('model-readiness',result['checks'])

    def test_screen_static_does_not_restart_models_or_voice(self):
        result=plan('transcriber',['screen/server/static/work-register.js'])
        self.assertEqual(result['components'],['screen-server'])
        self.assertFalse(result['model_services_potentially_affected'])
        self.assertNotIn('screen-schema-and-api-compatibility',result['review_reasons'])

    def test_voice_queue_does_not_reload_model_weights(self):
        result=plan('transcriber',['voice/orchestrator/jobs.py'])
        self.assertEqual(result['components'],['voice-api'])
        self.assertIn('voice-model-contract',result['checks'])
        self.assertFalse(result['model_services_potentially_affected'])

    def test_screen_server_change_checks_protocol_and_storage(self):
        result=plan('transcriber',['screen/server/app.py'])
        self.assertEqual(result['components'],['screen-server'])
        self.assertIn('sqlite-backup-api',result['checks'])
        self.assertTrue(result['review_required'])

    def test_portal_only(self):
        self.assertEqual(plan('transcriber',['portal/index.html'])['components'],['portal'])

    def test_client_is_separate_distribution(self):
        result=plan('transcriber',['screen/client/Agent.cs'])
        self.assertEqual(result['components'],['desktop-agent'])
        self.assertIn('separate-client-distribution',result['review_reasons'])

    def test_migration_cannot_be_classified_as_safe(self):
        result=plan('transcriber',['screen/server/migrations/v2.sql'])
        self.assertTrue(result['review_required'])
        self.assertIn('schema-encryption-or-model-change',result['review_reasons'])

    def test_unknown_path_fails_closed(self):
        result=plan('designer',['new-service/unknown.py'])
        self.assertEqual(result['components'],['image-worker','web'])
        self.assertIn('unmapped-path',result['review_reasons'])

    def test_runtime_data_is_not_treated_as_source_release(self):
        result=plan('transcriber',['data/session.json'])
        self.assertIn('runtime-or-generated-data-in-diff',result['review_reasons'])

    def test_docs_and_tests_do_not_deploy(self):
        result=plan('novotent',['docs/guide.md','backend/tests/test_auth.py'])
        self.assertFalse(result['components']);self.assertIn('affected-test-suite',result['checks'])

    def test_compose_change_requires_topology_review(self):
        result=plan('transcriber',['compose.override.yaml'])
        self.assertTrue(result['review_required'])
        self.assertIn('deployment-and-model-topology',result['review_reasons'])

    def test_invalid_paths_rejected(self):
        for path in ('../secret','/etc/passwd','C:/private','src/../../secret'):
            with self.subTest(path=path),self.assertRaises(ValueError):plan('novotent',[path])

    def test_mixed_changes_union_components(self):
        result=plan('transcriber',['portal/app.py','voice/orchestrator/jobs.py'])
        self.assertEqual(result['components'],['portal','voice-api'])

    def test_production_is_always_disabled(self):
        for project in ('novotent','designer','transcriber'):
            self.assertFalse(plan(project,['unknown.py'])['production_enabled'])

    def test_invalid_component_or_production_switch_is_rejected(self):
        rules=json.loads(Path(__file__).with_name('release_rules.json').read_text())
        rules['production_enabled']=True
        with self.assertRaises(ValueError):plan('novotent',['src/App.jsx'],rules)
        rules['production_enabled']=False
        rules['projects']['novotent']['rules'][0]['components']=['misspelled-component']
        with self.assertRaises(ValueError):plan('novotent',['src/App.jsx'],rules)

    def test_real_git_diff_includes_deleted_old_component(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            # A synthetic repository must not inherit partial per-command Git
            # config injected into the caller by an IDE or another test.
            git_env={key:value for key,value in os.environ.items() if not key.startswith('GIT_CONFIG_')}
            def git(*args):
                result=subprocess.run(['git','-C',folder,*args],capture_output=True,env=git_env)
                self.assertEqual(result.returncode,0,result.stderr.decode(errors='replace'))
                return result.stdout.decode().strip()
            git('init');git('config','user.name','Synthetic Test');git('config','user.email','synthetic@example.invalid')
            (root/'portal').mkdir();(root/'portal/app.py').write_text('old')
            git('add','.');git('commit','-m','synthetic baseline');base=git('rev-parse','HEAD')
            (root/'portal/app.py').unlink();(root/'voice/orchestrator').mkdir(parents=True)
            (root/'voice/orchestrator/jobs.py').write_text('new')
            git('add','.');git('commit','-m','synthetic replacement');head=git('rev-parse','HEAD')
            output=subprocess.check_output([sys.executable,str(Path(__file__).with_name('release_plan.py')),
                '--project','transcriber','--repo',folder,'--base',base,'--head',head],env=git_env)
            result=json.loads(output)
            self.assertEqual(result['components'],['portal','voice-api'])
            self.assertEqual(result['base'],base);self.assertEqual(result['head'],head)


if __name__=='__main__':unittest.main(verbosity=2)
