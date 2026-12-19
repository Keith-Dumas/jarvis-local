"""One-shot update of an existing Compute worker. Never changes keys or launches a job."""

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

ORIGINAL = "767b0ef94de2614783e3feb4a577ac87ae59533bffbf42b4d7a51632574751f1"
FILES = ("worker.py", "pool_session.py")
MAX_INPUT = 200_000


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate field")
    return obj


def directory(path, private=True):
    info = path.lstat()
    mode = stat.S_IMODE(info.st_mode)
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or mode & 0o7022
        or (private and mode != 0o700)
    ):
        raise ValueError("Unsafe directory")


def verify(file, limit):
    info = os.fstat(file.fileno())
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
        or info.st_size > limit
    ):
        raise ValueError("Unsafe worker file")


def read(path, limit=65536):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        verify(source, limit)
        data = source.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Worker file too large")
        return data


def locked(path, nonblocking=False):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    file = os.fdopen(fd, "r+b")
    try:
        verify(file, 0)
        fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
        return file
    except BaseException:
        file.close()
        raise


def token_record(obj, *, base=False):
    keys = {"token", "expires", "profiles"} if base else {"token", "expires"}
    if (
        type(obj) is not dict
        or set(obj) != keys
        or type(obj["expires"]) is not int
        or not 0 < obj["expires"] < 4102444800
        or type(obj["token"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", obj["token"])
        or (
            base
            and obj["profiles"]
            not in (["compression", "randomx"], ["compression", "randomx", "gpu-copy"])
        )
    ):
        raise ValueError("Invalid permit")
    return obj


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


def install(root, files, pool):
    if type(files) is not dict or set(files) != set(FILES):
        raise ValueError("Invalid update manifest")
    data = {}
    for name in FILES:
        raw = base64.b64decode(files[name], validate=True)
        if not 0 < len(raw) <= 65536:
            raise ValueError("Invalid source size")
        compile(raw, name, "exec")
        data[name] = raw
    worker, helper = (root / name for name in FILES)
    original = read(worker)
    if original != data[worker.name] and hashlib.sha256(original).hexdigest() != ORIGINAL:
        raise ValueError("Unrecognized worker")
    backup = root / "worker.py.before-pool"
    if os.path.lexists(backup):
        previous = read(backup)
        if previous != original and hashlib.sha256(previous).hexdigest() != ORIGINAL:
            raise ValueError("Unexpected backup")
    have_helper = os.path.lexists(helper)
    if have_helper and read(helper) != data[helper.name]:
        raise ValueError("Unexpected pool helper")
    permit = root / "pool-permit.json"
    with tempfile.TemporaryDirectory(dir=root) as directory_name:
        staging = Path(directory_name)
        for name in FILES:
            stage(staging / name, data[name])
        stage(staging / permit.name, json.dumps(pool).encode())
        if not os.path.lexists(backup):
            stage(staging / backup.name, original)
            publish(staging / backup.name, backup)
        if read(worker) != original:
            raise ValueError("Worker changed")
        # The separate grant is the activation point. Leave it absent until
        # both modules are complete and the old bridge has a private backup.
        if not have_helper:
            publish(staging / helper.name, helper)
        if original != data[worker.name]:
            os.replace(staging / worker.name, worker)
        publish(staging / permit.name, permit)


def apply(home, config):
    if type(config) is not dict or config.get("action") not in ("enable", "disable"):
        raise ValueError("Invalid setup action")
    enable = config["action"] == "enable"
    keys = {"action", "permit", "pool"}
    if set(config) != (keys | {"files"} if enable else keys):
        raise ValueError("Unexpected setup fields")
    base = token_record(config["permit"], base=True)
    pool = token_record(config["pool"])
    if pool["token"] == base["token"] or pool["expires"] != base["expires"]:
        raise ValueError("Invalid separate permission")
    if not home.is_absolute() or home.resolve(strict=True) != home:
        raise ValueError("Unsafe home path")
    for parent in (home, home / ".local", home / ".local/share"):
        directory(parent, private=False)
    root = home / ".local/share/jarvis-compute"
    run = root / "run"
    directory(root)
    directory(run)
    path = root / "pool-permit.json"
    with locked(run / "trial.guard"):
        actual = json.loads(read(root / "permit.json", 4096), object_pairs_hook=unique)
        if token_record(actual, base=True) != base:
            raise ValueError("Original permission mismatch")
        if os.path.lexists(path):
            saved = json.loads(read(path, 4096), object_pairs_hook=unique)
            if token_record(saved) != pool:
                raise ValueError("Pool permission mismatch")
            if not enable:
                # A running supervisor re-reads this file. Do not wait on its
                # resource lock to revoke the permission that tells it to stop.
                path.unlink()
                return
            if base["expires"] <= time.time():
                raise ValueError("Expired")
            # Retry after an ambiguous acknowledgement. Never rewrite an active setup.
            if type(config["files"]) is not dict or set(config["files"]) != set(FILES):
                raise ValueError("Invalid update manifest")
            for name in FILES:
                if base64.b64decode(config["files"][name], validate=True) != read(root / name):
                    raise ValueError("Installed scripts changed")
            return
        if enable:
            with locked(run / "trial.resource", nonblocking=True):
                if base["expires"] <= time.time():
                    raise ValueError("Expired")
                install(root, config["files"], pool)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError
        apply(Path.home(), json.loads(raw, object_pairs_hook=unique))
        print("ok")
    except Exception:
        sys.exit("Pool setup refused. Check registration, permissions and worker status.")
