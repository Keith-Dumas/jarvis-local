#!/usr/bin/env python3
"""Enroll or retire a private Compute PC. Uses your normal SSH login only during setup."""

import argparse
import base64
import hashlib
import json
import os
import secrets
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from jarvis import compute_metrics  # noqa: E402
from jarvis import compute_nodes as nodes  # noqa: E402

SOURCE = PROJECT / "deploy/compute"
DIGEST = "d4eeeea12d4c0f2e9e5c1e5421c7993f2627af00521465c9ad942457e519888c"


def remote(home, target, config):
    code = (SOURCE / "enroll.py").read_text()
    result = subprocess.run(
        [
            *nodes.SSH,
            *nodes.ssh_target(home, target),
            "/usr/bin/python3 -I -c " + shlex.quote(code),
        ],
        input=json.dumps(config).encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=60,
    )
    if result.returncode or result.stdout.strip() != b"ok":
        raise ValueError(
            "Worker setup failed. Check existing registration, trusted SSH access and permissions."
        )


def payload(path, action):
    doc = json.loads((path / "device.json").read_text())
    grant = {name: doc[name] for name in ("token", "expires", "profiles")}
    key = " ".join((path / "key.pub").read_text().split()[:2])
    return dict(action=action, permit=grant, key=key)


def add(reg, args):
    nodes.check_new_target(reg.root.parent, args.target)
    if not 1 <= args.days <= 30 or not nodes.valid_name(args.name):
        raise ValueError("Use a short lower-case name and an expiry of 1–30 days")
    label = args.label or args.name
    if not label.isprintable() or not 1 <= len(label) <= 64:
        raise ValueError("Use a short display label")
    base = reg.root / "devices"
    for path in (reg.root, base):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        nodes.private(path, True)
    path = base / args.name
    entries = reg._snapshots()
    if (
        os.path.lexists(path)
        or len(entries) >= nodes.MAX_WORKERS
        or any(item["target"] == args.target for item, _ in entries)
    ):
        raise ValueError("This name or PC is already registered, or all eight slots are in use")
    profiles = ["compression"]
    files = {
        "worker.py": (SOURCE / "worker.py").read_bytes(),
        "compute_metrics.py": (PROJECT / "src/jarvis/compute_metrics.py").read_bytes(),
    }
    if args.randomx_binary:
        if args.randomx_binary.stat().st_size != 9934136:
            raise ValueError("Expected the pinned XMRig 6.27.0 static binary")
        raw = args.randomx_binary.read_bytes()
        if hashlib.sha256(raw).hexdigest() != DIGEST:
            raise ValueError("Unexpected XMRig digest")
        profiles.append("randomx")
        files["xmrig"] = raw
    if args.gpu_copy:
        profiles.append("gpu-copy")
        files["gpu_copy.py"] = (SOURCE / "gpu_copy.py").read_bytes()
    doc = dict(
        id=args.name,
        label=label,
        target=args.target,
        expires=int(time.time()) + args.days * 86400,
        token=secrets.token_hex(32),
        profiles=profiles,
    )
    with tempfile.TemporaryDirectory(dir=reg.root) as temp:
        stage = Path(temp) / "device"
        stage.mkdir(mode=0o700)
        subprocess.run(
            [
                "/usr/bin/ssh-keygen",
                "-q",
                "-t",
                "ed25519",
                "-N",
                "",
                "-C",
                "compute",
                "-f",
                str(stage / "key"),
            ],
            check=True,
            timeout=10,
        )
        (stage / "key.pub").chmod(0o600)
        (stage / "device.json").write_text(json.dumps(doc))
        (stage / "paused").touch(mode=0o600)
        config = payload(stage, "add")
        config["files"] = {name: base64.b64encode(data).decode() for name, data in files.items()}
        stage.rename(path)
    try:
        remote(reg.root.parent, args.target, config)
    except Exception:
        # A lost acknowledgement can mean the key was installed. Keep the
        # private paused record to allow removal with the matching identity.
        raise ValueError(
            "Setup unconfirmed. A paused local record is retained. Check SSH and run remove if installed."
        ) from None
    reg.enable(args.name, True)
    try:
        item = reg._read(args.name)
        reply, _, _ = nodes.exchange(reg.root, item, {"type": "telemetry"}, threading.Event(), 6)
        compute_metrics.normalize(reply["telemetry"])
    except Exception:
        reg.enable(args.name, False)
        raise ValueError(
            "Enrolled but paused. Check the forced key and worker before resuming."
        ) from None
    print(
        f"Compute verified for {label} · {', '.join(profiles)} · {args.days} days. No jobs started."
    )


def remove(reg, name):
    if not nodes.valid_name(name):
        raise ValueError("Choose a registered PC")
    if nodes.role_held(reg.root, name) or any(
        os.path.lexists(reg.root / "roles" / f) for f in (name + ".json", "." + name + ".pending")
    ):
        raise ValueError(
            f"Return to Compute, then run scripts/compute_role_setup.py disable {name}"
        )
    if any(
        os.path.lexists(reg.root / "dual" / f) for f in (name + ".json", "." + name + ".pending")
    ):
        raise ValueError(
            f"Revoke the GPU trial first with scripts/compute_dual_setup.py disable {name}"
        )
    if any(
        os.path.lexists(reg.root / "dedicated" / f) for f in (name + ".json", name + ".releasing")
    ):
        raise ValueError(f"First run scripts/compute_dedicated_setup.py disable {name}")
    permissions = reg.root / "pool"
    if os.path.lexists(permissions):
        nodes.private(permissions, True)
        if any(os.path.lexists(permissions / f) for f in (name + ".json", "." + name + ".pending")):
            raise ValueError(
                f"First revoke pool access with scripts/compute_pool_setup.py disable {name}"
            )
    reg.enable(name, False)
    item = reg._read(name)
    path = reg.root / "devices" / name
    nodes.private(path / "key.pub")
    remote(reg.root.parent, item["target"], payload(path, "remove"))
    for file in ("key", "key.pub", "device.json", "paused"):
        (path / file).unlink()
    path.rmdir()
    print("Compute access removed. Other SSH keys are unchanged.")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    insert = commands.add_parser("add")
    insert.add_argument("name")
    insert.add_argument("target")
    insert.add_argument("--days", type=int, default=7)
    insert.add_argument("--label")
    insert.add_argument("--gpu-copy", action="store_true")
    insert.add_argument("--randomx-binary", type=Path)
    commands.add_parser("remove").add_argument("name")
    args = parser.parse_args()
    home = Path(os.getenv("JARVIS_HOME", "~/.local/share/jarvis")).expanduser().resolve()
    reg = nodes.Registry(SimpleNamespace(home=home))
    try:
        if args.action == "add":
            add(reg, args)
        else:
            remove(reg, args.name)
    except ValueError as error:
        parser.exit(1, str(error) + "\n")
    except (OSError, subprocess.SubprocessError):
        parser.exit(1, "Compute setup interrupted. Check SSH, files and permissions.\n")


if __name__ == "__main__":
    main()
