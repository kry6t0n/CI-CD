import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from designer_delivery import eligible, poll, stage

SHA = "a" * 40
RUN = {"id": 7, "head_sha": SHA, "head_branch": "main",
       "path": ".github/workflows/release.yml", "event": "push",
       "actor": {"login": "Lumitorus"}, "status": "completed", "conclusion": "success"}


class FakeGitHub:
    downloads = 0

    def api(self, route):
        if route == "":
            return {"private": True}
        if route.startswith("git/ref/"):
            return {"object": {"sha": SHA}}
        if route.endswith("/artifacts"):
            return {"artifacts": [{"id": 3, "name": "designer-linux-" + SHA, "expired": False}]}
        return {"workflow_runs": [RUN]}

    def download(self, run, name, destination):
        self.downloads += 1
        bundle = destination / "bundle"
        bundle.mkdir()
        data = b"synthetic compressed image"
        (bundle / "image.tar.gz").write_bytes(data)
        (bundle / "release.json").write_text(json.dumps({
            "schema": 1, "project": "designer-web", "commit": SHA,
            "image": "sha256:" + "b" * 64,
            "archive_sha256": hashlib.sha256(data).hexdigest()}))


class DeliveryTests(unittest.TestCase):
    def test_only_successful_expected_workflow_is_eligible(self):
        self.assertEqual(eligible([RUN], SHA, "main", ["Lumitorus"]), RUN)
        for patch in ({"conclusion": "failure"}, {"head_branch": "other"},
                      {"path": ".github/workflows/unrelated.yml"},
                      {"actor": {"login": "unknown"}}, {"status": "in_progress"}):
            self.assertIsNone(eligible([{**RUN, **patch}], SHA, "main", ["Lumitorus"]))

    def test_newer_failed_run_prevents_using_old_success(self):
        self.assertIsNone(eligible([RUN, {**RUN, "id": 8, "conclusion": "failure"}],
                                   SHA, "main", ["Lumitorus"]))

    def test_download_cache_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            github = FakeGitHub()
            config = {"branch": "main", "allowed_actors": ["Lumitorus"]}
            first = stage(root, config, github)
            second = stage(root, config, github)
            self.assertEqual(first, second)
            self.assertEqual(github.downloads, 1)
            (Path(first["directory"]) / "image.tar.gz").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                stage(root, config, github)
            self.assertEqual(github.downloads, 1)

    def test_changed_artifact_identity_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            github = FakeGitHub()
            config = {"branch": "main", "allowed_actors": ["Lumitorus"]}
            result = stage(root, config, github)
            (Path(result["directory"]) / "receipt.json").write_text("{}")
            with self.assertRaises(ValueError):
                stage(root, config, github)


class BusyDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        (self.root / 'delivery.json').write_text(json.dumps({
            'branch': 'main', 'allowed_actors': ['Lumitorus'],
            'repository': 'Lumitorus/easy_designer_easy', 'automatic': True}))
        self.runtime = Mock()
        self.runtime.active.return_value = {'commit': 'b' * 40}
        self.runtime.busy.return_value = False
        self.runtime.deploy.return_value = {'status': 'success'}
        self.github = Mock()
        self.github.api.side_effect = lambda route: ({'status': 'ahead'}
            if route.startswith('compare/') else {'object': {'sha': SHA}})
        self.patches = [patch('designer_runtime.Runtime', return_value=self.runtime),
                        patch('designer_runtime.drift', return_value=[]),
                        patch('designer_delivery.GitHub', return_value=self.github),
                        patch('designer_source.build_source', return_value={
                            'status': 'verified', 'commit': SHA,
                            'directory': str(self.root / 'incoming' / SHA)})]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def test_busy_before_quiesce_defers_without_switching_and_retries(self):
        self.runtime.busy.return_value = True
        self.assertEqual(poll(self.root, apply=True)['status'], 'deferred-busy')
        self.runtime.deploy.assert_not_called()
        self.runtime.busy.return_value = False
        self.assertEqual(poll(self.root, apply=True)['status'], 'success')
        self.runtime.deploy.assert_called_once()

    def test_worker_claim_race_does_not_permanently_block_revision(self):
        self.runtime.deploy.return_value = {
            'status': 'rejected', 'failure': 'Busy', 'recovery_errors': []}
        self.assertEqual(poll(self.root, apply=True)['status'], 'deferred-busy')
        saved = json.loads((self.root / 'delivery-result.json').read_text())
        self.assertEqual(saved['status'], 'deferred-busy')
        self.runtime.deploy.return_value = {'status': 'success'}
        self.assertEqual(poll(self.root, apply=True)['status'], 'success')
        self.assertEqual(self.runtime.deploy.call_count, 2)

    def test_real_failure_or_incomplete_recovery_still_blocks_retry(self):
        for journal in ({'status': 'rejected', 'failure': 'ValueError'},
                        {'status': 'recovery_required', 'failure': 'Busy',
                         'recovery_errors': ['resume']},
                        {'status': 'rolled_back', 'failure': 'Busy'}):
            with self.subTest(journal=journal):
                (self.root / 'delivery-result.json').unlink(missing_ok=True)
                self.runtime.deploy.reset_mock()
                self.runtime.deploy.return_value = journal
                self.assertEqual(poll(self.root, apply=True)['status'], journal['status'])
                self.assertEqual(poll(self.root, apply=True)['status'],
                                 'blocked-after-failed-deployment')
                self.runtime.deploy.assert_called_once()


if __name__ == "__main__":
    unittest.main()
