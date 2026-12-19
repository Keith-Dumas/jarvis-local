"""Maintain an expiring dedicated CPU role. No key, service or pool changes."""

import base64
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ORIGINAL = {
    "worker.py": "0db325a9f02b05e71d3e19b69389394f438bae37ef65d771ef341c185feeba27",
    "pool_session.py": "3f4232e9d10a40765eadd8ee55c1f6db75674e1b887e326e5135dfd0fb579b4f",
}
PRE_POOL = "767b0ef94de2614783e3feb4a577ac87ae59533bffbf42b4d7a51632574751f1"
MAX_INPUT = 200_000
MAX_SOURCE = 65536


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate field")
    return obj


def directory(path, private=False):
    info = path.lstat()
    mode = stat.S_IMODE(info.st_mode)
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or mode & 0o7022
        or (private and mode != 0o700)
    ):
        raise ValueError("Unsafe directory")


def checked(path, limit, *, lock=False):
    flags = os.O_RDWR | os.O_CREAT if lock else os.O_RDONLY
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    stream = os.fdopen(fd, "r+b" if lock else "rb")
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_size > limit
        ):
            raise ValueError("Unsafe worker file")
        if lock:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return stream
    except BaseException:
        stream.close()
        raise


def read(path, limit=MAX_SOURCE):
    with checked(path, limit) as stream:
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("File too large")
        return data


def verify(root, permit, *, removing=False):
    actual = json.loads(read(root / "permit.json", 4096), object_pairs_hook=unique)
    if (
        type(permit) is not dict
        or set(permit) != {"token", "expires", "profiles"}
        or type(permit["token"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", permit["token"])
        or type(permit["expires"]) is not int
        or not 0 < permit["expires"] < 4102444800
        or (not removing and permit["expires"] <= time.time())
        or permit["profiles"]
        not in (
            ["compression", "randomx"],
            ["compression", "randomx", "gpu-copy"],
        )
        or actual != permit
        or type(actual["expires"]) is not int
    ):
        raise ValueError("Expired or mismatched permission")


def idle(run):
    # A transient unit can be queued just before its supervisor acquires trial.resource.
    try:
        trial = json.loads(read(run / "trial.json", 4096), object_pairs_hook=unique)
    except FileNotFoundError:
        return
    if trial["state"] in ("starting", "running", "stopping"):
        cap = {"compression": 30, "randomx": 90, "gpu-copy": 25}[trial["profile"]]
        age = time.clock_gettime(time.CLOCK_BOOTTIME) - trial["start"]
        if not (age < 0 or age >= cap + 5):
            raise ValueError("Trial in progress")


def stage(path, data):
    with path.open("xb") as out:
        os.fchmod(out.fileno(), 0o600)
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def publish(source, dest):
    # Link, then drop the staging name. Never replace a conflicting file.
    os.link(source, dest)
    source.unlink()


def agent_off():
    status = subprocess.run(
        [
            "/usr/bin/systemctl",
            "--user",
            "show",
            "--property=LoadState,UnitFileState,ActiveState",
            "jarvis-agent.service",
        ],
        timeout=4,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    fields = sorted(status.stdout.splitlines())
    disabled = [b"ActiveState=inactive", b"LoadState=loaded", b"UnitFileState=disabled"]
    absent = [b"ActiveState=inactive", b"LoadState=not-found"]
    if status.returncode == 0 and fields == disabled:
        return
    if status.returncode in (0, 4) and fields in (absent, [*absent, b"UnitFileState="]):
        return
    raise ValueError("Disable and stop the AI agent first")


def install(root, files, expected, permit):
    if type(files) is not dict or files.keys() != ORIGINAL.keys():
        raise ValueError("Unexpected update manifest")
    originals, changes = {}, {}
    marker = root / "dedicated.json"
    offline_only = not os.path.lexists(root / "pool_session.py")
    if offline_only and os.path.lexists(root / "pool-permit.json"):
        raise ValueError("Missing enrolled pool helper")
    for name, digest in ORIGINAL.items():
        # A fresh RandomX-only enrollment has no pool helper. Never add one here.
        if offline_only and name == "pool_session.py":
            continue
        accepted = (digest, PRE_POOL) if offline_only else (digest,)
        raw = base64.b64decode(files[name], validate=True)
        if not 0 < len(raw) <= MAX_SOURCE:
            raise ValueError("Invalid source length")
        compile(raw, name, "exec")
        before = originals[name] = read(root / name)
        if raw != before:
            if hashlib.sha256(before).hexdigest() not in accepted:
                raise ValueError("Unexpected worker file")
            changes[name] = raw
        backup = root / (name + ".before-dedicated")
        if os.path.lexists(backup) and hashlib.sha256(read(backup)).hexdigest() not in accepted:
            raise ValueError("Unexpected worker backup")
    agent_off()
    if os.path.lexists(marker):
        if changes:
            raise ValueError("Active worker changed")
        return
    with tempfile.TemporaryDirectory(dir=root) as temp:
        staging = Path(temp)
        stage(staging / marker.name, json.dumps(expected).encode())
        for name, raw in changes.items():
            stage(staging / name, raw)
            backup = root / (name + ".before-dedicated")
            if not os.path.lexists(backup):
                stage(staging / backup.name, originals[name])
                publish(staging / backup.name, backup)
        verify(root, permit)
        for name in changes:
            if (
                read(root / name) != originals[name]
                or read(root / (name + ".before-dedicated")) != originals[name]
            ):
                raise ValueError("Worker changed during setup")
        for name in changes:
            os.replace(staging / name, root / name)
        # The marker is the activation point. Interrupted updates are safe to retry.
        agent_off()
        verify(root, permit)
        publish(staging / marker.name, marker)


def apply(home, config):
    if (
        os.geteuid() == 0
        or type(config) is not dict
        or config.get("action") not in ("enable", "disable")
    ):
        raise ValueError("Invalid operator or action")
    enable = config["action"] == "enable"
    if set(config) != ({"action", "permit", "files"} if enable else {"action", "permit"}):
        raise ValueError("Unexpected fields")
    if not home.is_absolute() or home.resolve(strict=True) != home:
        raise ValueError("Unsafe home")
    for parent in (home, home / ".local", home / ".local/share"):
        directory(parent)
    root = home / ".local/share/jarvis-compute"
    run = root / "run"
    directory(root, True)
    directory(run, True)
    base = config["permit"]
    verify(root, base, removing=not enable)
    marker = root / "dedicated.json"
    expected = dict(
        identity=hashlib.sha256(json.dumps(base, sort_keys=True).encode()).hexdigest(),
        expires=base["expires"],
        max_threads=12,
    )
    with (
        checked(run / "trial.guard", 0, lock=True),
        checked(run / "trial.resource", 0, lock=True),
    ):
        verify(root, base, removing=not enable)
        idle(run)
        if os.path.lexists(marker):
            current = json.loads(read(marker, 4096), object_pairs_hook=unique)
            if (
                current != expected
                or type(current["expires"]) is not int
                or type(current["max_threads"]) is not int
            ):
                raise ValueError("Unexpected existing role")
            if not enable:
                marker.unlink()
        if enable:
            install(root, config["files"], expected, base)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError
        apply(Path.home(), json.loads(raw, object_pairs_hook=unique))
        print("ok")
    except Exception:
        sys.exit("Dedicated setup refused. Check enrollment, worker files, agent and jobs.")
