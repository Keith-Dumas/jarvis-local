"""Install or revoke the optional GPU helper without starting any job."""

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

ORIGINAL = "2bfa56eb9eb3a09dd65036ccae523ce9f5f3d706094059e183ad675684e79d9f"
WILDRIG = (46896328, "c5028b7fb1159c06d8e795c87d0b0cfe56f3f5cac9d031473627668f192ae104")
# The original desktop relay behaves identically without a laptop profile.
# Keep that exact installed file on existing workers instead of replacing it.
DESKTOP_RELAY = "ee2295f88640cc0e8ccc5bf7be29cdb200514f51be9e964bda131b805d7e67ea"
MAX_INPUT = 300_000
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


def checked(path, limit, *, lock=False, mode=0o600):
    flags = os.O_RDWR | os.O_CREAT if lock else os.O_RDONLY
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    stream = os.fdopen(fd, "r+b" if lock else "rb")
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != mode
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
        or permit["profiles"] != ["compression", "randomx", "gpu-copy"]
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


def match(path, expected):
    actual = json.loads(read(path, 4096), object_pairs_hook=unique)
    if actual != expected or any(type(actual[k]) is not type(v) for k, v in expected.items()):
        raise ValueError("Permission mismatch")


def permissions(root, body):
    base, pool, token = body["permit"], body["pool"], body["token"]
    removing = body["action"] == "disable"
    verify(root, base, removing=removing)
    if (
        type(pool) is not dict
        or set(pool) != {"token", "expires"}
        or type(pool["expires"]) is not int
        or not 0 < pool["expires"] <= base["expires"]
        or (not removing and pool["expires"] <= time.time())
        or any(
            type(t) is not str or not re.fullmatch("[0-9a-f]{64}", t)
            for t in (pool["token"], token)
        )
        or len({token, pool["token"], base["token"]}) != 3
    ):
        raise ValueError("Invalid pool or GPU permission")
    identity = hashlib.sha256(json.dumps(base, sort_keys=True).encode()).hexdigest()
    # An interrupted enable can leave the hub's pending record even if a
    # parent grant never existed here. Revocation still verifies the exact
    # enrollment above and any installed GPU marker under the resource lock.
    if not removing:
        match(root / "pool-permit.json", pool)
        match(
            root / "dedicated.json",
            dict(identity=identity, expires=base["expires"], max_threads=12),
        )
    return dict(
        identity=identity,
        expires=pool["expires"],
        token=token,
        pool=hashlib.sha256(pool["token"].encode()).hexdigest(),
    )


def binary(folder):
    directory(folder, True)
    path = folder / "wildrig-ng"
    with os.scandir(folder) as entries:
        entry = next(entries, None)
        if entry is None or entry.name != path.name or next(entries, None) is not None:
            raise ValueError("Unexpected GPU directory")
    with checked(path, WILDRIG[0], mode=0o500) as stream:
        if (
            os.fstat(stream.fileno()).st_size != WILDRIG[0]
            or hashlib.file_digest(stream, "sha256").hexdigest() != WILDRIG[1]
        ):
            raise ValueError("Unknown executable")
    return path


def receive(folder, stream):
    folder.mkdir(mode=0o700)
    left = WILDRIG[0]
    with (folder / "wildrig-ng").open("xb") as output:
        while left:
            chunk = stream.read(min(left, 1 << 20))
            if not chunk:
                raise ValueError("Short transfer")
            output.write(chunk)
            left -= len(chunk)
        if stream.read(1):
            raise ValueError("Unexpected trailing data")
        output.flush()
        os.fchmod(output.fileno(), 0o500)
        os.fsync(output.fileno())
    binary(folder)


def apply(home, body, stream):
    if (
        os.geteuid() == 0
        or type(body) is not dict
        or body.get("action") not in ("enable", "disable")
    ):
        raise ValueError("Invalid operator or action")
    enable = body["action"] == "enable"
    keys = {"action", "permit", "pool", "token"}
    if set(body) != (keys | {"files"} if enable else keys):
        raise ValueError("Unexpected fields")
    if not home.is_absolute() or home.resolve(strict=True) != home:
        raise ValueError("Unsafe home")
    for parent in (home, home / ".local", home / ".local/share"):
        directory(parent)
    root = home / ".local/share/jarvis-compute"
    run = root / "run"
    directory(root, True)
    directory(run, True)
    marker = root / "dual-permit.json"
    folder = root / "dual"
    expected = permissions(root, body)
    with checked(run / "trial.guard", 0, lock=True), checked(run / "trial.resource", 0, lock=True):
        idle(run)
        permissions(root, body)
        active = os.path.lexists(marker)
        if active:
            match(marker, expected)
        if not enable:
            if stream.read(1):
                raise ValueError("Unexpected payload")
            if active:
                marker.unlink()
            if os.path.lexists(folder):
                binary(folder).unlink()
                folder.rmdir()
            return
        pool = root / "pool_session.py"
        helpers = (root / "gpu_session.py", root / "gpu_benchmark.py")
        backup = root / "pool_session.py.before-dual"
        files = body["files"]
        if type(files) is not dict or set(files) != {pool.name, *(h.name for h in helpers)}:
            raise ValueError("Invalid update manifest")
        previous = read(pool)
        saved = os.path.lexists(backup)
        if saved and hashlib.sha256(read(backup)).hexdigest() != ORIGINAL:
            raise ValueError("Unknown backup")
        if os.path.lexists(folder):
            binary(folder)
        elif active:
            raise ValueError("Missing GPU executable")
        with tempfile.TemporaryDirectory(dir=root) as temp:
            tmp = Path(temp)
            for name, encoded in files.items():
                raw = base64.b64decode(encoded, validate=True)
                if not 0 < len(raw) <= MAX_SOURCE:
                    raise ValueError("Invalid source size")
                compile(raw, name, "exec")
                stage(tmp / name, raw)
            change = previous != read(tmp / pool.name)
            if change and hashlib.sha256(previous).hexdigest() != ORIGINAL:
                raise ValueError("Unrecognized pool session")
            missing = []
            installed = {}
            for helper in helpers:
                if not os.path.lexists(helper):
                    missing.append(helper)
                else:
                    installed[helper] = read(helper)
                    if installed[helper] != read(tmp / helper.name) and not (
                        helper.name == "gpu_session.py"
                        and hashlib.sha256(installed[helper]).hexdigest() == DESKTOP_RELAY
                    ):
                        raise ValueError("Unexpected GPU helper")
            receive(tmp / "dual", stream)
            permissions(root, body)
            # The transfer can take several seconds. Recheck every file that
            # might have been replaced during that window before publishing.
            if read(pool) != previous or any(
                read(h) != expected_bytes for h, expected_bytes in installed.items()
            ):
                raise ValueError("Sources changed during upload")
            if active:
                match(marker, expected)
                binary(folder)
                if change or missing:
                    raise ValueError("Active installation changed")
                return
            if change and not saved:
                stage(tmp / backup.name, previous)
                publish(tmp / backup.name, backup)
            if read(pool) != previous or (change and read(backup) != previous):
                raise ValueError("Pool worker changed")
            for helper in missing:
                publish(tmp / helper.name, helper)
            if change:
                os.replace(tmp / pool.name, pool)
            if not os.path.lexists(folder):
                (tmp / "dual").rename(folder)
            binary(folder)
            permissions(root, body)
            stage(tmp / marker.name, json.dumps(expected).encode())
            publish(tmp / marker.name, marker)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        line = sys.stdin.buffer.readline(MAX_INPUT + 1)
        if len(line) > MAX_INPUT or not line.endswith(b"\n"):
            raise ValueError
        apply(Path.home(), json.loads(line, object_pairs_hook=unique), sys.stdin.buffer)
        print("ok")
    except Exception:
        sys.exit("GPU setup refused. Check grants, files and idle status.")
