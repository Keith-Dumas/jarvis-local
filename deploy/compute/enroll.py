"""One-shot operator setup via the PC owner's existing SSH access. Never run by the service."""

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
from datetime import datetime, timezone
from pathlib import Path

DIGEST = "d4eeeea12d4c0f2e9e5c1e5421c7993f2627af00521465c9ad942457e519888c"


def checked(path, folder=False):
    s = path.lstat()
    if (
        s.st_uid != os.getuid()
        or s.st_mode & 0o7022
        or not (stat.S_ISDIR if folder else stat.S_ISREG)(s.st_mode)
        or not folder
        and (s.st_nlink != 1 or s.st_size > 1048576)
    ):
        raise ValueError("Unsafe path")
    return stat.S_IMODE(s.st_mode)


def replace_keys(path, before, after, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(after)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        temp.chmod(mode)
        if checked(path) != mode or path.read_bytes() != before:
            raise ValueError("SSH permissions changed during setup")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def apply(home, config):
    os.umask(0o077)
    setup = home / ".ssh"
    checked(setup, True)
    data = home / ".local/share"
    for directory in (home / ".local", data):
        directory.mkdir(mode=0o700, exist_ok=True)
        checked(directory, True)
    root = data / "jarvis-compute"
    permit = config["permit"]
    key = config["key"]
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", key):
        raise ValueError("Unexpected public key")
    tag = hashlib.sha256(key.encode()).hexdigest()[:16]
    expiry = datetime.fromtimestamp(permit["expires"], timezone.utc).strftime("%Y%m%d%H%M%SZ")
    line = (
        f'restrict,expiry-time="{expiry}",command="/usr/bin/python3 -I .local/share/jarvis-compute/worker.py" '
        f"{key} jarvis-compute-{tag}\n"
    ).encode()
    path = setup / "authorized_keys"
    mode = checked(path)
    with path.open("rb") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        before = file.read()
        if config["action"] == "remove":
            checked(root, True)
            checked(root / "permit.json")
            if (
                before.splitlines(keepends=True).count(line) != 1
                or json.loads((root / "permit.json").read_bytes()) != permit
            ):
                raise ValueError("No matching Compute permission")
            # Allow removal only when no transient unit is still working.
            with (
                (root / "run/trial.guard").open("a") as guard,
                (root / "run/trial.resource").open("a") as resource,
            ):
                fcntl.flock(guard, fcntl.LOCK_EX)
                fcntl.flock(resource, fcntl.LOCK_EX | fcntl.LOCK_NB)
                archive = data / (".retired-compute-" + tag)
                if os.path.lexists(archive):
                    raise ValueError("Archive path in use")
                replace_keys(path, before, before.replace(line, b"", 1), mode)
                root.rename(archive)
                (archive / "permit.json").unlink()
                (archive / "pool-permit.json").unlink(missing_ok=True)
                (archive / "dedicated.json").unlink(missing_ok=True)
                (archive / "xmrig").unlink(missing_ok=True)
            return
        if (
            config["action"] != "add"
            or permit["expires"] - time.time() < 120
            or os.path.lexists(root)
            or key.encode() in before
            or b" jarvis-compute-" in before
        ):
            raise ValueError("Already paired or expired")
        expected = {"worker.py", "compute_metrics.py"}
        if "randomx" in permit["profiles"]:
            expected.add("xmrig")
        if "gpu-copy" in permit["profiles"]:
            expected.add("gpu_copy.py")
        if set(config["files"]) != expected:
            raise ValueError("Unexpected file manifest")
        with tempfile.TemporaryDirectory(dir=data) as temporary:
            stage = Path(temporary) / "worker"
            stage.mkdir(mode=0o700)
            (stage / "run").mkdir(mode=0o700)
            (stage / "permit.json").write_text(json.dumps(permit))
            for name, encoded in config["files"].items():
                raw = base64.b64decode(encoded, validate=True)
                if name == "xmrig":
                    if len(raw) != 9934136 or hashlib.sha256(raw).hexdigest() != DIGEST:
                        raise ValueError("Unexpected benchmark build")
                else:
                    compile(raw, name, "exec")
                out = stage / name
                out.write_bytes(raw)
                out.chmod(0o500 if name == "xmrig" else 0o600)
            backup = setup / ("authorized_keys.before-compute-" + tag)
            with backup.open("xb") as f:
                f.write(before)
            stage.rename(root)
            try:
                newline = b"" if not before or before.endswith(b"\n") else b"\n"
                replace_keys(path, before, before + newline + line, mode)
            except Exception:
                root.rename(stage)
                raise


if __name__ == "__main__":
    try:
        apply(Path.home(), json.loads(sys.stdin.buffer.read(16 * 1024 * 1024)))
        print("ok")
    except Exception:
        sys.exit("Compute setup failed. Check the registration, access and worker status.")
