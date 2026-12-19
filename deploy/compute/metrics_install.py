"""One-shot telemetry update for an enrolled Compute worker, run over operator SSH."""

import base64
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time
from pathlib import Path

ORIGINAL = "bd1a4efd161f9f1e694a7bcf1cce33825fddce4f1af807b8634193e618092682"
MAX_INPUT = 96 * 1024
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


def verify(root, permit):
    actual = json.loads(read(root / "permit.json", 4096), object_pairs_hook=unique)
    if (
        type(permit) is not dict
        or set(permit) != {"token", "expires", "profiles"}
        or type(permit["token"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", permit["token"])
        or type(permit["expires"]) is not int
        or not time.time() < permit["expires"] < 4102444800
        or permit["profiles"]
        not in (
            ["compression"],
            ["compression", "randomx"],
            ["compression", "gpu-copy"],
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
    with path.open("xb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def apply(home, config):
    if (
        type(config) is not dict
        or set(config) != {"permit", "source"}
        or type(config["source"]) is not str
    ):
        raise ValueError("Invalid telemetry update")
    raw = base64.b64decode(config["source"], validate=True)
    if not 0 < len(raw) <= MAX_SOURCE:
        raise ValueError("Invalid telemetry source")
    compile(raw, "compute_metrics.py", "exec")
    if not home.is_absolute() or home.resolve(strict=True) != home:
        raise ValueError("Unsafe home path")
    for parent in (home, home / ".local", home / ".local/share"):
        directory(parent)
    root = home / ".local/share/jarvis-compute"
    run = root / "run"
    directory(root, True)
    directory(run, True)
    # Even creating missing lock files requires the matching enrollment.
    verify(root, config["permit"])
    target = root / "compute_metrics.py"
    backup = root / "compute_metrics.py.before-gpu"
    with (
        checked(run / "trial.guard", 0, lock=True),
        checked(run / "trial.resource", 0, lock=True),
    ):
        verify(root, config["permit"])
        idle(run)
        original = read(target)
        saved = os.path.lexists(backup)
        if saved and hashlib.sha256(read(backup)).hexdigest() != ORIGINAL:
            raise ValueError("Unexpected telemetry backup")
        if original == raw:
            return
        if hashlib.sha256(original).hexdigest() != ORIGINAL:
            raise ValueError("Unrecognized telemetry file")
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            staged = Path(tmp) / target.name
            stage(staged, raw)
            if not saved:
                copy = Path(tmp) / backup.name
                stage(copy, original)
                os.link(copy, backup)
                copy.unlink()
            verify(root, config["permit"])
            if read(target) != original or read(backup) != original:
                raise ValueError("Telemetry files changed")
            os.replace(staged, target)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError
        apply(Path.home(), json.loads(raw, object_pairs_hook=unique))
        print("ok")
    except Exception:
        sys.exit("Telemetry update refused. Check worker status, permissions and registration.")
