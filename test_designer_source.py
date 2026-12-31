import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from designer_source import build_source

SHA = "a" * 40


class SourceGitHub:
    def api(self, route):
        if route == "":
            return {"private": True}
        if route.startswith("git/ref/"):
            return {"object": {"sha": SHA}}
        if route.startswith("commits/"):
            return {"committer": {"login": "Lumitorus"}}
        if route.startswith("compare/"):
            return {"status": "ahead"}
        raise AssertionError("Source mode must not access Actions: " + route)


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.config = {"repository": "Lumitorus/easy_designer_easy",
                       "allowed_actors": ["Lumitorus"]}

    @patch("designer_source.run")
    def test_current_revision_never_builds(self, command):
        self.assertEqual(build_source(self.root, self.config, SourceGitHub(), SHA)["status"], "already-current")
        command.assert_not_called()

    @patch("designer_source.run")
    def test_cache_reuse_never_needs_actions_or_build(self, command):
        bundle = self.root / "incoming" / SHA
        bundle.mkdir(parents=True)
        data = b"compressed image"
        (bundle / "image.tar.gz").write_bytes(data)
        manifest = {"schema": 1, "project": "designer-web", "commit": SHA,
                    "image": "sha256:" + "b" * 64, "archive_sha256": hashlib.sha256(data).hexdigest()}
        (bundle / "release.json").write_text(json.dumps(manifest))
        receipt = hashlib.sha256((bundle / "release.json").read_bytes()).hexdigest()
        (self.root / "source-receipts.json").write_text(json.dumps({SHA: receipt}))
        self.assertEqual(build_source(self.root, self.config, SourceGitHub())["status"], "verified")
        command.assert_not_called()
        (bundle / "image.tar.gz").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            build_source(self.root, self.config, SourceGitHub())
        command.assert_not_called()

    @patch("designer_source.run")
    def test_unapproved_author_never_builds(self, command):
        self.config["allowed_actors"] = ["other"]
        with self.assertRaises(ValueError):
            build_source(self.root, self.config, SourceGitHub())
        command.assert_not_called()

    @patch("designer_source.run")
    @patch("designer_source.shutil.disk_usage")
    def test_low_disk_blocks_clone_and_build(self, usage, command):
        usage.return_value.free = 1024**3
        with self.assertRaisesRegex(ValueError, "disk space"):
            build_source(self.root, self.config, SourceGitHub())
        command.assert_not_called()

    @patch('designer_source.verify')
    @patch('designer_source.package_local')
    @patch('designer_source.subprocess.check_output', return_value=b'Dockerfile\0')
    @patch('designer_source.shutil.disk_usage')
    @patch('designer_source.run')
    def test_both_build_stages_use_writable_docker_state(self, command, usage, files, package, verify):
        usage.return_value.free = 10 * 1024**3
        def fake_command(args, log, cwd=None, timeout=1200, env=None):
            if args[:3] == ['gh', 'repo', 'clone']:
                checkout = Path(args[4])
                (checkout / 'public').mkdir(parents=True)
                (checkout / 'Dockerfile').write_text('FROM scratch AS deps\n')
            elif args[:2] == ['docker', 'build']:
                self.assertEqual(Path(env['DOCKER_CONFIG']), self.root / 'docker-config')
                self.assertEqual(Path(env['BUILDX_CONFIG']), self.root / 'docker-config/buildx')
                self.assertTrue(Path(env['DOCKER_CONFIG']).is_dir())
        def fake_package(image, revision, destination):
            destination.mkdir()
            (destination / 'release.json').write_text('{}')
        command.side_effect = fake_command
        package.side_effect = fake_package
        self.assertEqual(build_source(self.root, self.config, SourceGitHub())['status'], 'verified')
        builds = [call for call in command.call_args_list if call.args[0][:2] == ['docker', 'build']]
        self.assertEqual(len(builds), 2)


if __name__ == "__main__":
    unittest.main()
