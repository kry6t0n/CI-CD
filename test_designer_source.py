import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from designer_source import build_source, cache_candidates, maintain_build_cache, owned_cache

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
        maintenance = patch('designer_source.maintain_build_cache')
        maintenance.start()
        self.addCleanup(maintenance.stop)
        commands = patch('designer_source.cache_command', return_value='')
        commands.start()
        self.addCleanup(commands.stop)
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
                (checkout / 'Dockerfile').write_text('FROM scratch AS deps\nRUN npm run build\n')
            elif args[:2] == ['docker', 'build']:
                self.assertIn('RUN : easy-designer-managed-build-v1 && npm run build',
                              (Path(cwd) / 'Dockerfile').read_text())
                if '--target' in args:
                    self.assertIn('RUN : easy-designer-managed-tests-v1 && npm test',
                                  (Path(cwd) / 'Dockerfile.source-check').read_text())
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


class CachePolicyTests(unittest.TestCase):
    def row(self, identity, date, **changes):
        return {'ID': identity, 'CreatedAt': date, 'Description': '[builder 2/3] COPY . .',
                'Shared': False, 'Reclaimable': True, 'Parents': [], **changes}

    def test_only_owned_unused_private_records_except_two_newest(self):
        rows = [self.row('old', '2020'), self.row('second', '2021'), self.row('new', '2022'),
                self.row('foreign', '2010'), self.row('shared', '2011', Shared=True),
                self.row('inuse', '2012', Reclaimable=False)]
        self.assertEqual(cache_candidates(rows, {'old','second','new','shared','inuse'}), ['old'])

    def test_protected_build_keeps_its_old_parent(self):
        rows = [self.row('old', '2010'), self.row('b', '2021'), self.row('c', '2022'),
                self.row('build', '2023', Description='easy-designer-managed-build-v1', Parents=['old'])]
        self.assertEqual(cache_candidates(rows, {r['ID'] for r in rows}), [])

    def test_registry_learns_marked_build_and_copy_but_never_dependencies(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [self.row('copy', '2020', Parents=['deps']),
                    self.row('deps', '2020', Description='npm ci'),
                    self.row('build', '2020', Description='mount easy-designer-managed-build-v1', Parents=['copy']),
                    self.row('other', '2020')]
            self.assertEqual(owned_cache(root, rows), {'build','copy'})

    def test_cleanup_uses_exact_ids_and_daemon_age_filter_without_other_operations(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [self.row('old', '2020'),self.row('b','2021'),self.row('c','2022')]
            (root/'managed-build-cache.json').write_text(json.dumps(['old','b','c']))
            commands = []
            def command(root, *args):
                commands.append(args)
                return '\n'.join(json.dumps(r) for r in rows) if args[0]=='du' else ''
            with patch('designer_source.cache_command', side_effect=command), \
                    patch('designer_source.shutil.disk_usage') as usage:
                usage.return_value.free = 7*1024**3
                maintain_build_cache(root, force=True)
            self.assertIn(('prune','--force','--filter=id=old','--filter=until=48h'),commands)
            self.assertTrue(all(c[0] in ('du','prune') for c in commands))

    def test_sufficient_space_does_not_prune_and_recent_check_skips_scan(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            with patch('designer_source.cache_command',return_value='') as command, \
                    patch('designer_source.shutil.disk_usage') as usage:
                usage.return_value.free=10*1024**3
                maintain_build_cache(root)
                maintain_build_cache(root)
                self.assertEqual(command.call_count,1)


if __name__ == "__main__":
    unittest.main()
