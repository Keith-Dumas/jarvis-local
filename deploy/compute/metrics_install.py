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
GPU_METRICS = "5fc5762ca5220b6828bb50efb8d8db603e758c45bc52a37918fbcde169858ece"
DRM_METRICS = "f5b6f8ede1a96d5fef4956c7e093425b9bd876cb589fbd7504bf3048308cda9b"
AI_WORKER = "39a97f3e457ee327ecd7887b91f94649415417f532acaa2343211e093be64f01"
ROLE_HELPER = "f3de7cc4fc20b656809bb69dc97e1ad513bc25f9f64084da87ba8d07335ceb27"
MAX_INPUT = 180 * 1024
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


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _ai_update(root, config):
    """Only upgrade a known, paired worker while its AI reservation remains intact."""

    def doc(path):
        return json.loads(read(path, 4096), object_pairs_hook=unique)

    grant = doc(root / "role-permit.json")
    reservation = doc(root / "run/ai-role.json")
    binding = hashlib.sha256(json.dumps(config["permit"], sort_keys=True).encode()).hexdigest()
    if (
        type(config["role_token"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", config["role_token"])
        or grant["token"] != config["role_token"]
        or grant["binding"] != binding
        or type(grant["expires"]) is not int
        or grant["expires"] <= time.time()
        or grant["expires"] != min(grant["agent_expires"], config["permit"]["expires"])
        or reservation != {k: grant[k] for k in ("binding", "agent_expires", "unit_sha256")}
        or hashlib.sha256(read(root / "role_switch.py")).hexdigest() != ROLE_HELPER
    ):
        raise ValueError("Invalid AI role installation")
    worker = base64.b64decode(config["worker"], validate=True)
    if not 0 < len(worker) <= MAX_SOURCE:
        raise ValueError("Invalid worker length")
    compile(worker, "worker.py", "exec")
    current = read(root / "worker.py")
    if current != worker and hashlib.sha256(current).hexdigest() != AI_WORKER:
        raise ValueError("Unexpected AI worker")
    return worker


def apply(home, config):
    if (
        type(config) is not dict
        or set(config) not in ({"permit", "source"}, {"permit", "source", "worker", "role_token"})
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
    # Skip-version installs and upgrades must both preserve the exact previous source.
    # Only known shipping versions qualify. Never rotate over an operator edit.
    # Already-issued quick kits enforce an exact worker file list on removal.
    # Keep their recovery file next to the directory so old kits can still revoke.
    backup = root / "compute_metrics.py.before-hardware"
    if config["permit"]["profiles"] == ["compression"]:
        backup = root.parent / "jarvis-compute-metrics.py.before-hardware"
    backups = {
        ORIGINAL: root / "compute_metrics.py.before-gpu",
        GPU_METRICS: backup,
        DRM_METRICS: backup.with_suffix(".before-sleep-check"),
    }
    with (
        checked(run / "trial.guard", 0, lock=True),
        checked(run / "trial.resource", 0, lock=True),
    ):
        verify(root, config["permit"])
        idle(run)
        files = [(target, raw, backups)]
        if "worker" in config:
            files.append(
                (
                    root / "worker.py",
                    _ai_update(root, config),
                    {AI_WORKER: root / "worker.py.before-hardware"},
                )
            )
        # Stage and validate the entire update before publishing. A retry after
        # interruption skips the installed sensor and finishes the worker update.
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            updates = []
            for target, data, backups in files:
                original = read(target)
                for digest, path in backups.items():
                    if os.path.lexists(path) and hashlib.sha256(read(path)).hexdigest() != digest:
                        raise ValueError("Unexpected telemetry backup")
                if original == data:
                    continue
                backup = backups.get(hashlib.sha256(original).hexdigest())
                if backup is None:
                    raise ValueError("Unrecognized telemetry file")
                staged = Path(tmp) / target.name
                stage(staged, data)
                if not os.path.lexists(backup):
                    copy = Path(tmp) / backup.name
                    stage(copy, original)
                    os.link(copy, backup)
                    copy.unlink()
                    sync_directory(backup.parent)
                updates.append((target, staged, data, original, backup))
            for target, staged, data, original, backup in updates:
                verify(root, config["permit"])
                if "worker" in config:
                    _ai_update(root, config)
                if read(target) != original or read(backup) != original or read(staged) != data:
                    raise ValueError("Telemetry files changed")
                os.replace(staged, target)
                sync_directory(root)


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
