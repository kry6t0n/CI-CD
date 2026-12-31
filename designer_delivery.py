"""Pull verified designer artifacts from a configured GitHub repository."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from designer_release import verify


def atomic_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    temporary.chmod(0o600)
    os.replace(temporary, path)


class GitHub:
    def __init__(self, repository):
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
            raise ValueError("Invalid repository")
        self.repository = repository

    def api(self, route):
        return json.loads(subprocess.check_output(
            ["gh", "api", "repos/" + self.repository + ("/" + route if route else "")],
            text=True, timeout=60))

    def download(self, run, name, destination):
        subprocess.run(["gh", "run", "download", str(run), "--repo", self.repository,
                        "--name", name, "--dir", str(destination)], check=True, timeout=1200)


def eligible(runs, head, branch, actors):
    candidates = [run for run in runs
                  if run.get("head_sha") == head and run.get("head_branch") == branch
                  and run.get("path") == ".github/workflows/release.yml"
                  and run.get("event") in ("push", "workflow_dispatch")
                  and run.get("actor", {}).get("login", "").casefold()
                  in {actor.casefold() for actor in actors}]
    if not candidates:
        return None
    latest = max(candidates, key=lambda run: run["id"])
    return latest if latest.get("status") == "completed" and latest.get("conclusion") == "success" else None


def stage(root, config, github):
    if not github.api("")["private"]:
        raise ValueError("Expected a private application repository")
    head = github.api("git/ref/heads/" + config["branch"])["object"]["sha"]
    if not re.fullmatch("[a-f0-9]{40}", head):
        raise ValueError("Invalid branch revision")
    run = eligible(github.api("actions/runs?branch=" + config["branch"] + "&per_page=50")["workflow_runs"],
                   head, config["branch"], config["allowed_actors"])
    if not run:
        return {"status": "waiting-for-verified-build", "commit": head}
    expected = "designer-linux-" + head
    artifacts = [item for item in github.api("actions/runs/" + str(run["id"]) + "/artifacts")["artifacts"]
                 if item["name"] == expected and not item["expired"]]
    if len(artifacts) != 1:
        raise ValueError("Expected one unexpired release artifact")
    identity = {"commit": head, "run": run["id"], "artifact": artifacts[0]["id"]}
    incoming = root / "incoming"
    incoming.mkdir(exist_ok=True)
    destination = incoming / head
    if destination.exists():
        if json.loads((destination / "receipt.json").read_text()) != identity:
            raise ValueError("Cached artifact identity changed")
        verify(destination, head)
        return {**identity, "status": "verified", "directory": str(destination)}
    with tempfile.TemporaryDirectory(dir=incoming, prefix="download-") as temporary:
        work = Path(temporary)
        github.download(run["id"], expected, work)
        bundle = work / "bundle" if (work / "bundle").is_dir() else work
        if verify(bundle, head)['schema'] != 1:
            raise ValueError('Downloaded artifacts require a portable image archive')
        # Only the manifest and compressed image are promoted into the cache.
        promoted = work / "promoted"
        promoted.mkdir()
        for name in ("release.json", "image.tar.gz"):
            source = bundle / name
            if source.is_symlink() or not source.is_file():
                raise ValueError("Unexpected artifact file")
            shutil.copyfile(source, promoted / name)
        atomic_json(promoted / "receipt.json", identity)
        promoted.rename(destination)
    return {**identity, "status": "verified", "directory": str(destination)}


def poll(root, apply=False, build_only=False):
    root = Path(root).resolve(strict=True)
    config = json.loads((root / "delivery.json").read_text())
    if config["branch"] != "main" or not config["allowed_actors"]:
        raise ValueError("Expected main branch and configured release actors")
    if build_only:
        if apply:
            raise ValueError("Build-only mode cannot deploy")
        from designer_source import build_source
        return build_source(root, config, GitHub(config["repository"]))
    from designer_runtime import Runtime, drift
    runtime = Runtime(root)
    runtime.recover()
    github = GitHub(config["repository"])
    active = runtime.active()
    provider = config.get("provider", "linux-source")
    if provider == "linux-source":
        from designer_source import build_source
        result = build_source(root, config, github, active["commit"])
    elif provider == "github-actions":
        result = stage(root, config, github)
    else:
        raise ValueError("Unknown build provider")
    if result["status"] == "already-current":
        runtime.health(active)
        return result
    if result["status"] != "verified":
        return result
    if active["commit"] == result["commit"]:
        runtime.health(active)
        return {**result, "status": "already-current"}
    if not apply:
        return result
    previous_result = root / "delivery-result.json"
    if previous_result.exists():
        previous = json.loads(previous_result.read_text())
        if (previous.get("commit") == result["commit"]
                and previous.get("status") in ("rejected", "rolled_back", "recovery_required")):
            return {**result, "status": "blocked-after-failed-deployment"}
    if not config.get("automatic"):
        raise ValueError("Automatic delivery has not been commissioned")
    if drift(runtime):
        raise ValueError("Production drift requires reconciliation")
    # Busy image workers are a temporary condition, not a rejected release.
    if runtime.busy():
        return {**result, "status": "deferred-busy"}
    comparison = github.api("compare/" + active["commit"] + "..." + result["commit"])
    if comparison["status"] != "ahead":
        raise ValueError("Candidate does not descend from active release")
    # Recheck head immediately before entering the existing deployment lock.
    if github.api("git/ref/heads/main")["object"]["sha"] != result["commit"]:
        return {**result, "status": "superseded"}
    def check_head():
        if github.api("git/ref/heads/main")["object"]["sha"] != result["commit"]:
            raise ValueError("Branch changed before switching")
    runtime.before_switch = check_head
    journal = runtime.deploy(Path(result["directory"]))
    status = journal["status"]
    if (status == "rejected" and journal.get("failure") == "Busy"
            and not journal.get("recovery_errors")):
        # A worker may claim a job after the early check but before quiescing.
        # Retry only when the previous instance was verified and writes resumed.
        status = "deferred-busy"
    outcome = {**result, "status": status,
               "failure": journal.get("failure"),
               "recovery_errors": journal.get("recovery_errors", [])}
    atomic_json(root / "delivery-result.json", outcome)
    return outcome


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--build-only", action="store_true")
    args = parser.parse_args()
    # A timer may overlap a slow download. flock releases automatically on exit.
    import fcntl
    with (args.root / "delivery.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(json.dumps(poll(args.root, args.apply, args.build_only)))
