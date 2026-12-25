#!/usr/bin/env python3
"""Provision or revoke optional GPU pool access. No mining, key or service changes."""

import argparse
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from types import SimpleNamespace

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT / "src"), str(PROJECT / "scripts")]
import compute_gpu_sample as gpu  # noqa: E402
from compute_dedicated_setup import source  # noqa: E402
from compute_pool_setup import create_pending  # noqa: E402

from jarvis import compute_dedicated, compute_pool  # noqa: E402
from jarvis import compute_nodes as nodes  # noqa: E402


def remote(home, target, body, binary=None):
    code = source("dual_install.py").decode()
    # Private unlinked temporary input lets ssh stream the payload with bounded
    # memory. The archive, its configuration and credentials never enter argv.
    with tempfile.TemporaryFile() as stream:
        stream.write(json.dumps(body).encode() + b"\n")
        if binary:
            with binary.open("rb") as file:
                gpu.checked(file, gpu.WILDRIG)
                shutil.copyfileobj(file, stream, 1 << 20)
        stream.seek(0)
        result = subprocess.run(
            [
                *nodes.SSH,
                *nodes.ssh_target(home, target),
                "/usr/bin/python3 -I -c " + shlex.quote(code),
            ],
            stdin=stream,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=90,
        )
    if result.returncode or result.stdout.strip() != b"ok":
        raise ValueError("Worker refused GPU setup.")


def record(path, expected, other):
    revision = nodes.private(path)
    if stat.S_IMODE(path.lstat().st_mode) != 0o600:
        raise ValueError("Check private permission files.")
    doc = json.loads(path.read_bytes())
    if (
        type(doc) is not dict
        or set(doc) != set(expected) | {"token", "expires"}
        or type(doc["expires"]) is not int
        or any(doc[k] != v for k, v in expected.items())
        or type(doc["token"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", doc["token"])
        or doc["token"] in other
        or nodes.private(path) != revision
    ):
        raise ValueError("Unexpected permission record.")
    return doc


def change(registry, name, archive, folder):
    root = registry.root
    item, stamp, token = nodes._load(root, name)
    enable = archive is not None
    binding = compute_dedicated.binding(item, stamp, token)
    pool = record(root / "pool" / (name + ".json"), dict(binding=binding), {token})
    if (
        item["profiles"] != ["compression", "randomx", "gpu-copy"]
        or not 0 < pool["expires"] <= item["expires"]
    ):
        raise ValueError("A registered GPU and RandomX worker with pool access is required.")
    expected = dict(
        binding=binding,
        expires=pool["expires"],
        pool=hashlib.sha256(pool["token"].encode()).hexdigest(),
    )
    previous = {token, pool["token"]}
    marker = folder / (name + ".json")
    pending = folder / ("." + name + ".pending")
    active, retry = os.path.lexists(marker), os.path.lexists(pending)
    if active and retry:
        raise ValueError("Conflicting GPU permissions.")
    if active or retry:
        doc = record(marker if active else pending, expected, previous)
    elif enable:
        doc = dict(expected, token=secrets.token_hex(32))
        if doc["token"] in previous:
            raise ValueError("GPU access needs a distinct token.")
    else:
        raise ValueError("No matching GPU permission.")
    body = dict(
        action="enable" if enable else "disable",
        permit=dict(token=token, expires=item["expires"], profiles=item["profiles"]),
        pool=dict(token=pool["token"], expires=pool["expires"]),
        token=doc["token"],
    )
    if not enable:
        if active:
            marker.rename(pending)
        try:
            remote(root.parent, item["target"], body)
        except (ValueError, OSError, subprocess.SubprocessError):
            raise ValueError("Disabled locally. Retry disable to confirm worker cleanup.") from None
        pending.unlink()
        return

    def current():
        if (
            not registry._current(item, stamp)
            or (item, stamp) not in registry._snapshots()
            or compute_dedicated.target(root, name) != item["target"]
            or compute_pool.permission(root, name)[:3] != (item, stamp, pool)
        ):
            raise ValueError("Enable requires a current, dedicated GPU and CPU pool worker.")

    current()
    body["files"] = {
        n: base64.b64encode(source(n)).decode()
        for n in ("pool_session.py", "gpu_session.py", "gpu_benchmark.py")
    }
    with tempfile.TemporaryDirectory() as temp:
        gpu.prepare_wildrig(archive, Path(temp))
        current()
        if not active and not retry:
            create_pending(pending, doc)
        try:
            remote(root.parent, item["target"], body, Path(temp) / "wildrig-ng")
            current()
            if record(marker if active else pending, expected, previous) != doc:
                raise ValueError
        except (ValueError, OSError, subprocess.SubprocessError):
            raise ValueError(
                "GPU setup unconfirmed. Retry enable when idle or use disable."
            ) from None
    if not active:
        if os.path.lexists(marker):
            raise ValueError("Conflicting GPU permission.")
        pending.rename(marker)


def run(registry, action, name, *, wildrig=None):
    if (
        os.geteuid() == 0
        or action not in ("enable", "disable")
        or not nodes.valid_name(name)
        or (action == "enable") != (wildrig is not None)
    ):
        raise ValueError("Use an unprivileged account and supply --wildrig only for enable.")
    root = registry.root
    nodes.private(root, True)
    with contextlib.ExitStack() as stack:
        for key in ("pool", "dedicated", "dual"):
            folder = root / key
            if key == "dual" and action == "enable":
                folder.mkdir(mode=0o700, exist_ok=True)
            nodes.private(folder, True)
            if stat.S_IMODE(folder.lstat().st_mode) != 0o700:
                raise ValueError("Check private Compute directories.")
            fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        change(registry, name, wildrig, root / "dual")


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("enable", "disable"))
    parser.add_argument("name")
    parser.add_argument(
        "--wildrig", type=Path, help="Pinned WildRig 1.0.14 Linux .tar.gz for enable"
    )
    args = parser.parse_args(argv)
    home = Path(os.getenv("JARVIS_HOME", "~/.local/share/jarvis")).expanduser().resolve()
    try:
        run(
            nodes.Registry(SimpleNamespace(home=home)), args.action, args.name, wildrig=args.wildrig
        )
    except ValueError as error:
        parser.exit(1, str(error) + "\n")
    except (
        OSError,
        KeyError,
        TypeError,
        SyntaxError,
        subprocess.SubprocessError,
        tarfile.TarError,
        RecursionError,
    ):
        parser.exit(1, "GPU setup unconfirmed. Check worker, grants, files and SSH.\n")
    print(f"GPU permission {args.action}d for {args.name}. No jobs started.")


if __name__ == "__main__":
    main()
