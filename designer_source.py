"""Build an exact main revision on Linux, without GitHub Actions."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone

from designer_release import package_local, verify

MANAGED_MARKER = 'easy-designer-managed-'
REVIEWED_CACHE_IDS = ('p9mfbu39y4wrji06qtlm6wfib', 'ndsdgyey5j7thfm8k918bbqp0',
                      'w4vqnb1o1hsed4imfzg18a6vh', 'ld58fsp9ju6kemfhhf739nvmt')
COPY_STAGES = ('[builder 2/3] COPY . .', '[source-tests 1/2] COPY . .')


def cache_command(root, *args):
    directory = root / 'docker-config'
    directory.mkdir(mode=0o700, exist_ok=True)
    env = {**os.environ, 'DOCKER_CONFIG': str(directory),
           'BUILDX_CONFIG': str(directory / 'buildx')}
    return subprocess.check_output(['docker', 'buildx', *args], env=env,
                                   text=True, timeout=180)


def owned_cache(root, records):
    """Only our explicit build markers, their COPY parents, and reviewed IDs."""
    path = root / 'managed-build-cache.json'
    owned = set(json.loads(path.read_text())) if path.exists() else set(REVIEWED_CACHE_IDS)
    by_id = {row['ID']: row for row in records}
    for row in records:
        if MANAGED_MARKER not in row.get('Description', ''):
            continue
        owned.add(row['ID'])
        for parent in row.get('Parents') or []:
            if by_id.get(parent, {}).get('Description') in COPY_STAGES:
                owned.add(parent)
    owned.intersection_update(by_id)
    from designer_delivery import atomic_json
    atomic_json(path, sorted(owned))
    return owned


def cache_candidates(records, owned):
    groups = {}
    for row in records:
        if row['ID'] in owned:
            groups.setdefault(row.get('Description', ''), []).append(row)
    protected = set()
    for rows in groups.values():
        # Keep at least the two newest records of every managed stage.
        protected.update(row['ID'] for row in sorted(rows,
            key=lambda row: row.get('CreatedAt', ''), reverse=True)[:2])
    by_id = {row['ID']: row for row in records}
    pending = list(protected)
    while pending:
        for parent in by_id.get(pending.pop(), {}).get('Parents') or []:
            if parent not in protected:
                protected.add(parent)
                pending.append(parent)
    return [row['ID'] for row in records if row['ID'] in owned
            and row['ID'] not in protected and row.get('Reclaimable') is True
            and row.get('Shared') is False]


def maintain_build_cache(root, force=False):
    """Bounded cache-only maintenance; never touches images or filesystem data."""
    receipt = root / 'automatic-cache-cleanup.json'
    free = shutil.disk_usage(root).free
    previous = json.loads(receipt.read_text()) if receipt.exists() else {}
    interval = 3600 if free < 6 * 1024**3 else 6 * 3600
    if not force and time.time() - previous.get('checked_at', 0) < interval:
        return previous
    records = [json.loads(line) for line in cache_command(root, 'du', '--format=json').splitlines() if line]
    owned = owned_cache(root, records)
    candidates = cache_candidates(records, owned)
    attempted = []
    if free < 8 * 1024**3:
        for identity in candidates[:32]:
            if shutil.disk_usage(root).free >= 8 * 1024**3:
                break
            # Recheck on the daemon immediately before the exact-ID operation.
            current = [json.loads(line) for line in cache_command(root, 'du', '--format=json').splitlines() if line]
            row = next((item for item in current if item['ID'] == identity), None)
            if not row or not row.get('Reclaimable') or row.get('Shared'):
                continue
            cache_command(root, 'prune', '--force', '--filter=id=' + identity,
                          '--filter=until=48h')
            attempted.append(identity)
    result = {'status': 'checked', 'checked_at': time.time(),
              'free_before': free, 'free_after': shutil.disk_usage(root).free,
              'owned_records': len(owned), 'eligible_records': len(candidates),
              'attempted_ids': attempted, 'keep_newest_per_stage': 2,
              'minimum_unused_hours': 48, 'target_free_bytes': 8 * 1024**3}
    from designer_delivery import atomic_json
    atomic_json(receipt, result)
    return result


def verify_cache_age_guard(root):
    receipt = root / 'cache-age-guard.json'
    if receipt.exists():
        return json.loads(receipt.read_text())
    records = [json.loads(line) for line in cache_command(root, 'du', '--format=json').splitlines() if line]
    selected = None
    for row in records:
        if row['ID'] not in REVIEWED_CACHE_IDS or row.get('Shared') or not row.get('Reclaimable'):
            continue
        born = datetime.fromisoformat(row['CreatedAt'][:19]).replace(tzinfo=timezone.utc).timestamp()
        if 0 <= time.time() - born < 24 * 3600:
            selected = row['ID']
            break
    if selected is None:
        raise ValueError('No reviewed fresh cache available for age-guard test')
    cache_command(root, 'prune', '--force', '--filter=id=' + selected, '--filter=until=48h')
    after = [json.loads(line) for line in cache_command(root, 'du', '--format=json').splitlines() if line]
    if not any(row['ID'] == selected for row in after):
        raise ValueError('Fresh cache was not preserved by daemon age filter')
    result = {'status': 'passed', 'fresh_record_preserved': True, 'filter': 'until=48h'}
    from designer_delivery import atomic_json
    atomic_json(receipt, result)
    return result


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
        maintain_build_cache(root)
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
    maintain_build_cache(root, force=True)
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
            dockerfile = dockerfile.replace('RUN npm run build',
                'RUN : easy-designer-managed-build-v1 && npm run build')
            (checkout / 'Dockerfile').write_text(dockerfile)
            # The test target shares the existing npm-ci dependency layer.
            target = ("\nFROM deps AS source-tests\nCOPY . .\n"
                      "RUN : easy-designer-managed-tests-v1 && npm test -- --runInBand && printf passed > /tmp/designer-tests-passed\n"
                      "FROM scratch AS source-test-result\n"
                      "COPY --from=source-tests /tmp/designer-tests-passed /designer-tests-passed\n")
            (checkout / "Dockerfile.source-check").write_text(dockerfile + target)
            run(["docker", "build", "--target", "source-test-result", "-f",
                 "Dockerfile.source-check", "."], log, checkout, env=build_env)
            (checkout / "Dockerfile.source-check").unlink()
            image = "designer-source:" + head
            run(["docker", "build", "--platform", "linux/amd64", "-t", image, "."],
                log, checkout, env=build_env)
            owned_cache(root, [json.loads(line) for line in cache_command(
                root, 'du', '--format=json').splitlines() if line])
            bundle = work / "bundle"
            package_local(image, head, bundle)
            verify(bundle, head)
            bundle.rename(destination)
    receipts[head] = hashlib.sha256((destination / "release.json").read_bytes()).hexdigest()
    from designer_delivery import atomic_json
    atomic_json(receipts_path, receipts)
    return {"status": "verified", "commit": head, "directory": str(destination)}
