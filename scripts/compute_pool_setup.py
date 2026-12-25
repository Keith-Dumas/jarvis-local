#!/usr/bin/env python3
"""Manage a separate pool permit for one enrolled RandomX worker. Never starts mining."""

import argparse
import base64
import fcntl
import json
import os
import re
import secrets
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
    raw = path.read_bytes()
    compile(raw, name, "exec")
    return raw


def remote(home, target, config):
    # Operator SSH is used only for this fixed installer. Neither token is in argv.
    code = source("pool_install.py").decode()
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
        raise ValueError("Worker refused the pool permission change.")


def read_record(path, expected, base_token):
    nodes.private(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        info = os.fstat(f.fileno())
        if stat.S_IMODE(info.st_mode) != 0o600 or not stat.S_ISREG(info.st_mode):
            raise ValueError("Check pool permission file access.")
        doc = json.loads(f.read(8193))
    if (
        type(doc) is not dict
        or set(doc) != {"token", "binding", "expires"}
        or type(doc["token"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", doc["token"])
        or doc["token"] == base_token
        or type(doc["expires"]) is not int
        or doc["expires"] != expected["expires"]
        or doc["binding"] != expected["binding"]
    ):
        raise ValueError("This pool permission belongs to a different registration.")
    return doc


def create_pending(path, doc):
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        stage = Path(tmp) / "record"
        with stage.open("x") as out:
            os.fchmod(out.fileno(), 0o600)
            json.dump(doc, out)
            out.flush()
            os.fsync(out.fileno())
        os.link(stage, path)


def change(registry, action, name, folder):
    if action == "disable" and any(
        os.path.lexists(registry.root / "dual" / f)
        for f in (name + ".json", "." + name + ".pending")
    ):
        raise ValueError(
            f"Revoke the GPU trial first with scripts/compute_dual_setup.py disable {name}"
        )
    item, stamp, original = nodes._load(registry.root, name)
    if "randomx" not in item["profiles"]:
        raise ValueError("This worker needs an existing RandomX registration.")
    if action == "enable" and (
        not item["enabled"]
        or item["expires"] <= time.time()
        or (item, stamp) not in registry._snapshots()
    ):
        raise ValueError("Enable requires a current, unpaused RandomX worker.")
    expected = dict(expires=item["expires"], binding=compute_pool.binding(item, stamp, original))
    active = folder / (name + ".json")
    pending = folder / ("." + name + ".pending")
    exists, recovery = os.path.lexists(active), os.path.lexists(pending)
    if exists and recovery:
        raise ValueError("Conflicting pool permission files. Check the private setup directory.")
    if exists or recovery:
        doc = read_record(active if exists else pending, expected, original)
    elif action == "enable":
        doc = dict(expected, token=secrets.token_hex(32))
        if doc["token"] == original:
            raise ValueError("Could not create a separate permission.")
    else:
        raise ValueError("This PC has no local pool permission.")
    permit = dict(token=original, expires=item["expires"], profiles=item["profiles"])
    pool = dict(token=doc["token"], expires=doc["expires"])
    payload = dict(action=action, permit=permit, pool=pool)
    if action == "disable":
        # Stop local authorization before asking the worker to revoke its copy.
        # Retain the exact token for a retry if the acknowledgement is lost.
        if exists:
            active.rename(pending)
        try:
            remote(registry.root.parent, item["target"], payload)
        except (ValueError, OSError, subprocess.SubprocessError):
            raise ValueError(
                "Disabled locally. Remote revocation unconfirmed. Retry disable on this PC."
            ) from None
        pending.unlink()
        return
    if exists:
        compute_pool.check(registry, name)
        return
    payload["files"] = {
        key: base64.b64encode(source(key)).decode() for key in ("worker.py", "pool_session.py")
    }
    if not recovery:
        create_pending(pending, doc)
    try:
        remote(registry.root.parent, item["target"], payload)
        if (
            not registry._current(item, stamp)
            or read_record(pending, expected, original) != doc
            or os.path.lexists(active)
        ):
            raise ValueError
    except (ValueError, OSError, subprocess.SubprocessError):
        raise ValueError(
            "Setup unconfirmed. Pool access is off locally. Retry enable or use disable to revoke."
        ) from None
    pending.rename(active)
    try:
        compute_pool.check(registry, name)
    except BaseException:
        active.rename(pending)
        try:
            remote(
                registry.root.parent,
                item["target"],
                dict(action="disable", permit=permit, pool=pool),
            )
            pending.unlink()
        except (ValueError, OSError, subprocess.SubprocessError):
            raise ValueError(
                "Check failed. Access is off locally. Retry disable to confirm remote revocation."
            ) from None
        raise ValueError(
            "Check failed. The new permission was revoked. Check worker readiness."
        ) from None


def run(registry, action, name):
    if action not in ("enable", "disable", "check") or not nodes.valid_name(name):
        raise ValueError("Use enable, disable or check with a registered worker name.")
    if action == "check":
        compute_pool.check(registry, name)
        return
    nodes.private(registry.root, True)
    folder = registry.root / "pool"
    if action == "enable":
        folder.mkdir(mode=0o700, exist_ok=True)
    nodes.private(folder, True)
    if stat.S_IMODE(folder.lstat().st_mode) != 0o700:
        raise ValueError("The pool permissions directory must be private.")
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        change(registry, action, name, folder)
    finally:
        os.close(fd)


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("enable", "disable", "check"))
    parser.add_argument("name", help="Registered Compute worker name")
    args = parser.parse_args(argv)
    home = Path(os.getenv("JARVIS_HOME", "~/.local/share/jarvis")).expanduser().resolve()
    registry = nodes.Registry(SimpleNamespace(home=home))
    try:
        run(registry, args.action, args.name)
    except ValueError as error:
        parser.exit(1, str(error) + "\n")
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, RecursionError):
        parser.exit(
            1, "Pool setup interrupted. Check files, permissions and worker connectivity.\n"
        )
    result = {"enable": "enabled and checked", "disable": "revoked", "check": "verified"}
    print(f"Pool permission {result[args.action]} for {args.name}. No mining started.")


if __name__ == "__main__":
    main()
