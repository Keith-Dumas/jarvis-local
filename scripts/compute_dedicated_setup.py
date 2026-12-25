#!/usr/bin/env python3
"""Select dedicated CPU mode for one enrolled RandomX PC. Never changes services."""

import argparse
import base64
import fcntl
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from jarvis import compute_nodes as nodes  # noqa: E402
from jarvis import compute_pool  # noqa: E402

SOURCE = PROJECT / "deploy/compute"


def source(name):
    path = SOURCE / name
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("Check the Compute deployment files.")
    info = path.lstat()
    if info.st_uid != os.getuid() or info.st_mode & 0o7002 or info.st_nlink != 1:
        raise ValueError("Unsafe worker source.")
    raw = path.read_bytes()
    compile(raw, name, "exec")
    return raw


def remote(home, target, config):
    # Operator SSH is used only for this fixed installer. No token is in argv.
    code = source("dedicated_install.py").decode()
    result = subprocess.run(
        [
            *nodes.SSH,
            *nodes.ssh_target(home, target),
            "/usr/bin/python3 -I -c " + shlex.quote(code),
        ],
        input=json.dumps(config).encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=45,
    )
    if result.returncode or result.stdout.strip() != b"ok":
        raise ValueError(
            "Worker refused the role change. Check the agent is inactive and disabled, jobs idle, and files unchanged."
        )


def publish(path, doc):
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        stage = Path(tmp) / "record"
        with stage.open("x") as out:
            os.fchmod(out.fileno(), 0o600)
            json.dump(doc, out)
            out.flush()
            os.fsync(out.fileno())
        os.link(stage, path)


def matches(path, expected):
    revision = nodes.private(path)
    if stat.S_IMODE(path.lstat().st_mode) != 0o600:
        raise ValueError("Check private dedicated role access.")
    doc = json.loads(path.read_bytes())
    if (
        doc != expected
        or type(doc["expires"]) is not int
        or type(doc["max_threads"]) is not int
        or nodes.private(path) != revision
    ):
        raise ValueError("Unexpected existing dedicated role.")


def run(registry, action, name):
    if os.geteuid() == 0 or action not in ("enable", "disable") or not nodes.valid_name(name):
        raise ValueError("Use an unprivileged account and a registered worker name.")
    item, stamp, token = nodes._load(registry.root, name)
    enable = action == "enable"
    if (
        "randomx" not in item["profiles"]
        or (enable and (item["expires"] <= time.time() or not item["enabled"]))
        or (item, stamp) not in registry._snapshots()
    ):
        raise ValueError("A current RandomX registration is required. Resume it before enabling.")
    folder = registry.root / "dedicated"
    folder.mkdir(mode=0o700, exist_ok=True)
    nodes.private(folder, True)
    if stat.S_IMODE(folder.lstat().st_mode) != 0o700:
        raise ValueError("Check the private dedicated role directory.")
    marker = folder / (name + ".json")
    expected = dict(
        binding=compute_pool.binding(item, stamp, token), expires=item["expires"], max_threads=12
    )
    payload = dict(
        action=action, permit=dict(token=token, expires=item["expires"], profiles=item["profiles"])
    )
    if enable:
        payload["files"] = {
            n: base64.b64encode(source(n)).decode() for n in ("worker.py", "pool_session.py")
        }
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not enable and (
            nodes.role_held(registry.root, name)
            or any(
                os.path.lexists(registry.root / "roles" / f)
                for f in (name + ".json", "." + name + ".pending")
            )
        ):
            raise ValueError(
                f"Return to Compute, then run scripts/compute_role_setup.py disable {name}"
            )
        # GPU setup holds this same directory lock until it has published or
        # revoked its permission. Check both records inside the critical section.
        if not enable and any(
            os.path.lexists(registry.root / "dual" / f)
            for f in (name + ".json", "." + name + ".pending")
        ):
            raise ValueError(
                f"Revoke the GPU trial first with scripts/compute_dual_setup.py disable {name}"
            )
        # An expired role can only be removed. Recheck the exact enrollment in both cases.
        if nodes._load(registry.root, name) != (item, stamp, token) or (
            enable and item["expires"] <= time.time()
        ):
            raise ValueError("Registration changed.")
        pending = folder / (name + ".releasing")
        exists = os.path.lexists(marker)
        if os.path.lexists(pending):
            matches(pending, expected)
            if enable or exists:
                raise ValueError("Retry disable to confirm the previous removal first.")
        if exists:
            matches(marker, expected)
            if not enable:
                marker.rename(pending)
        try:
            remote(registry.root.parent, item["target"], payload)
        except (ValueError, OSError, subprocess.SubprocessError):
            if not enable:
                raise ValueError(
                    "Disabled locally. Retry disable when the worker is idle to confirm removal."
                ) from None
            raise
        if not enable and os.path.lexists(pending):
            matches(pending, expected)
            pending.unlink()
        if enable:
            if not registry._current(item, stamp):
                raise ValueError("Registration changed. Check the remote role before retrying.")
            if not exists:
                publish(marker, expected)
            matches(marker, expected)
    finally:
        os.close(fd)


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("enable", "disable"))
    parser.add_argument("name", help="Registered Compute worker name")
    args = parser.parse_args(argv)
    home = Path(os.getenv("JARVIS_HOME", "~/.local/share/jarvis")).expanduser().resolve()
    try:
        run(nodes.Registry(SimpleNamespace(home=home)), args.action, args.name)
    except ValueError as error:
        parser.exit(1, str(error) + "\n")
    except (OSError, SyntaxError, subprocess.SubprocessError, TypeError, KeyError, RecursionError):
        parser.exit(1, "Dedicated setup unconfirmed. Check source, SSH and worker status.\n")
    print(f"Dedicated mode {args.action}d for {args.name}. No service changes or jobs started.")


if __name__ == "__main__":
    main()
