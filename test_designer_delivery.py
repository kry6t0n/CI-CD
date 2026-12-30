import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from designer_delivery import eligible, stage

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


if __name__ == "__main__":
    unittest.main()
