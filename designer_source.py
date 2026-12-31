"""Build an exact main revision on Linux, without GitHub Actions."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from designer_release import package_local, verify


def run(args, log, cwd=None, timeout=1200, env=None):
    subprocess.run(args, cwd=cwd, stdout=log, stderr=subprocess.STDOUT,
                   check=True, timeout=timeout, env=env)


def build_source(root, config, github, active_commit=None):
    if not github.api("")["private"]:
        raise ValueError("Expected a private repository")
    head = github.api("git/ref/heads/main")["object"]["sha"]
    if not re.fullmatch("[a-f0-9]{40}", head):
        raise ValueError("Invalid revision")
    if head == active_commit:
        return {"status": "already-current", "commit": head}
    metadata = github.api("commits/" + head)
    actor = metadata.get("committer") or {}
    if actor.get("login") == "web-flow" and metadata.get("commit", {}).get("verification", {}).get("verified"):
        actor = metadata.get("author") or {}
    if actor.get("login", "").casefold() not in {a.casefold() for a in config["allowed_actors"]}:
        raise ValueError("Unapproved source author")
    if active_commit:
        if github.api("compare/" + active_commit + "..." + head)["status"] != "ahead":
            raise ValueError("Source does not descend from active release")
    incoming = root / "incoming"
    incoming.mkdir(exist_ok=True)
    destination = incoming / head
    receipts_path = root / "source-receipts.json"
    receipts = json.loads(receipts_path.read_text()) if receipts_path.exists() else {}
    if destination.exists():
        verify(destination, head)
        actual = hashlib.sha256((destination / "release.json").read_bytes()).hexdigest()
        if receipts.get(head) != actual:
            raise ValueError("Cached source receipt mismatch")
        return {"status": "verified", "commit": head, "directory": str(destination)}
    if shutil.disk_usage(root).free < config.get("minimum_build_free_bytes", 5 * 1024**3):
        raise ValueError("Insufficient disk space for source build; production unchanged")
    logs = root / "logs"
    logs.mkdir(exist_ok=True)
    # ProtectHome=read-only makes Buildx activity writes under /root fail.
    # Keep both Docker CLI and Buildx state within the service's writable root.
    docker_config = root / "docker-config"
    docker_config.mkdir(mode=0o700, exist_ok=True)
    build_env = {**os.environ, "DOCKER_CONFIG": str(docker_config),
                 "BUILDX_CONFIG": str(docker_config / "buildx")}
    with tempfile.TemporaryDirectory(dir=incoming, prefix="source-") as temporary:
        work = Path(temporary)
        checkout = work / "application"
        with (logs / (head + ".log")).open("wb") as log:
            run(["gh", "repo", "clone", config["repository"], str(checkout),
                 "--", "--no-checkout", "--depth", "1", "--branch", "main", "-c", "core.autocrlf=false",
                 "-c", "credential.helper=!gh auth git-credential"], log)
            run(["git", "checkout", "--detach", head], log, checkout, 60)
            files = subprocess.check_output(["git", "ls-files", "-z"], cwd=checkout).decode().split("\0")
            if any((checkout / name).is_symlink() for name in files if name):
                raise ValueError("Source links are not supported")
            for file in checkout.glob(".env*"):
                if file.is_file() and file.name != ".env.example":
                    file.unlink()
            (checkout / "public/release.json").write_text(json.dumps({
                "project": "designer-web", "commit": head}), encoding="utf-8")
            dockerfile = (checkout / "Dockerfile").read_text()
            # The test target shares the existing npm-ci dependency layer.
            target = ("\nFROM deps AS source-tests\nCOPY . .\n"
                      "RUN npm test -- --runInBand && printf passed > /tmp/designer-tests-passed\n"
                      "FROM scratch AS source-test-result\n"
                      "COPY --from=source-tests /tmp/designer-tests-passed /designer-tests-passed\n")
            (checkout / "Dockerfile.source-check").write_text(dockerfile + target)
            run(["docker", "build", "--target", "source-test-result", "-f",
                 "Dockerfile.source-check", "."], log, checkout, env=build_env)
            (checkout / "Dockerfile.source-check").unlink()
            image = "designer-source:" + head
            run(["docker", "build", "--platform", "linux/amd64", "-t", image, "."],
                log, checkout, env=build_env)
            bundle = work / "bundle"
            package_local(image, head, bundle)
            verify(bundle, head)
            bundle.rename(destination)
    receipts[head] = hashlib.sha256((destination / "release.json").read_bytes()).hexdigest()
    from designer_delivery import atomic_json
    atomic_json(receipts_path, receipts)
    return {"status": "verified", "commit": head, "directory": str(destination)}
