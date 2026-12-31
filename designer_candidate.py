"""Verify a source-built image against copied configuration without switching production."""
import base64
import json
from pathlib import Path
import secrets
import struct
import shutil
import subprocess
import tempfile
import time

from designer_delivery import GitHub, atomic_json
from designer_release import docker, load
from designer_runtime import free_port, http
from deploykit import tree_digest


def verify_candidate(root):
    root = Path(root)
    config = json.loads((root / "delivery.json").read_text())
    head = GitHub(config["repository"]).api("git/ref/heads/main")["object"]["sha"]
    bundle = root / "incoming" / head
    metadata = load(bundle, head)
    current = json.loads(docker("inspect", "easy-designer-kts"))[0]
    required = {"/app/config": "config", "/app/src/config": "src-config"}
    mounts = {m["Destination"]: m for m in current["Mounts"]}
    if not required.keys() <= mounts.keys():
        raise ValueError("Unexpected production mounts")
    if shutil.disk_usage(root).free < 1024**3:
        raise ValueError("Insufficient trial disk space")
    with tempfile.TemporaryDirectory(prefix="candidate-", dir=root) as temporary:
        work = Path(temporary)
        originals = {}
        for target, name in required.items():
            source = Path(mounts[target]["Source"])
            originals[target] = tree_digest(source)
            shutil.copytree(source, work / name, symlinks=False)
            if tree_digest(work / name) != originals[target]:
                raise ValueError("Configuration changed during copy")
        for name in ("enhancements", "backups"):
            (work / name).mkdir()
        port = free_port()
        args = ["run", "-d", "--label", "designer.preflight=true",
                "--security-opt", "no-new-privileges",
                "-p", f"127.0.0.1:{port}:3000",
                "--env", "IMAGE_GPU_TOKEN=" + secrets.token_hex(32),
                "--env", "ENHANCEMENT_DATA_DIR=/app/data/enhancements"]
        for name, target in (("config", "/app/config"), ("src-config", "/app/src/config"),
                             ("enhancements", "/app/data/enhancements"), ("backups", "/app/backups")):
            args += ["--mount", f"type=bind,src={work / name},dst={target}"]
        identity = docker(*args, metadata["image"])
        try:
            deadline = time.monotonic() + 120
            while True:
                try:
                    code, body = http(port, "/release.json")
                    if code == 200 and body.get("commit") == head:
                        break
                except (OSError, ValueError):
                    pass
                if time.monotonic() > deadline:
                    raise ValueError("Candidate readiness failed")
                time.sleep(1)
            code, body = http(port, "/api/camera-views/load")
            if code != 200 or body.get("status") != "success":
                raise ValueError("Camera API failed")
            payload = {"geometry": {"width": 18, "length": 50, "sidewallHeight": 4, "height": 9}}
            code, body = http(port, "/api/geometry/preview", payload, timeout=60)
            if code != 200 or body.get("status") != "success":
                raise ValueError("Geometry API failed")
            code, body = http(port, "/api/geometry/screenshots",
                              {**payload, "angles": ["front"], "output": {"width": 640, "height": 480}}, timeout=240)
            if code != 200 or body.get("status") != "success" or not body.get("screenshots"):
                raise ValueError("Screenshot API failed")
            url = body["screenshots"][0]["url"]
            png = base64.b64decode(url.split(",", 1)[1], validate=True)
            if (not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) < 1000
                    or struct.unpack('>II', png[16:24]) != (640, 480)):
                raise ValueError("Invalid screenshot PNG")
            (root / "candidate-front.png").write_bytes(png)
            after = json.loads(docker("inspect", "easy-designer-kts"))[0]
            if after["Id"] != current["Id"] or after["Image"] != current["Image"]:
                raise ValueError("Production identity changed during trial")
            if any(tree_digest(Path(mounts[target]["Source"])) != originals[target] for target in required):
                raise ValueError("Production configuration changed during trial")
            report = {"status": "candidate-verified", "commit": head, "image": metadata["image"],
                      "production_image": current["Image"], "production_changed": False,
                      "checks": ["served-revision", "cameras", "geometry", "screenshot-png", "configuration"]}
            atomic_json(root / "candidate-result.json", report)
            print(json.dumps(report), flush=True)
        finally:
            docker("rm", "--force", identity)


if __name__ == "__main__":
    verify_candidate("/var/lib/designer-delivery")
