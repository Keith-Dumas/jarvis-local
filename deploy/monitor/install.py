"""Owner-only, one-shot enrollment. The restricted worker never imports this file."""

import base64
import fcntl
import hashlib
import ipaddress
import json
import os
import pwd
import re
import stat
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def check(path, directory=False):
    st = path.lstat()
    if (
        st.st_uid != os.getuid()
        or st.st_mode & 0o7022
        or not (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode))
        or not directory
        and (st.st_nlink != 1 or st.st_size > 1048576)
    ):
        raise ValueError
    return stat.S_IMODE(st.st_mode)


def identity(data):
    # A multiplexed SSH session ignores a new -oHostKeyAlias and login. Verify
    # its actual account, server address and installed ED25519 host key too.
    src, _, dst, _ = os.environ["SSH_CONNECTION"].split()
    host = Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text().split()
    remote = pwd.getpwuid(os.getuid()).pw_name + "@" + dst
    if (
        remote != data["destination"]
        or " ".join(host[:2]) != data["host_key"]
        or (data["action"] == "install" and data["from_ip"] not in (None, src))
    ):
        raise ValueError


def line_for(data):
    key = data["key"]
    if not re.fullmatch(r"ssh-ed25519 [a-zA-Z0-9+/]{68}", key):
        raise ValueError
    source = data["from_ip"]
    restrict = f'from="{ipaddress.IPv4Address(source)}",' if source is not None else ""
    expiry = datetime.fromtimestamp(data["expires"], timezone.utc).strftime("%Y%m%d%H%M%SZ")
    return (
        f'restrict,{restrict}expiry-time="{expiry}",'
        'command="/usr/bin/python3 -I -B .local/share/jarvis-monitor/worker.py" '
        f"{key} jarvis-monitor\n"
    ).encode()


def write(path, content):
    with path.open("xb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    path.chmod(0o600)


def replace_keys(keys, mode, before, after, backup):
    if before == after:
        return
    if not os.path.lexists(backup):
        write(backup, before)
    if check(backup) != 0o600 or backup.read_bytes() != before:
        raise ValueError
    with tempfile.TemporaryDirectory(dir=keys.parent) as temp:
        new = Path(temp) / "keys"
        write(new, after)
        new.chmod(mode)
        if check(keys) != mode or keys.read_bytes() != before:
            raise ValueError
        os.replace(new, keys)


def apply(home, data):
    if data["action"] not in ("install", "revoke"):
        raise ValueError
    identity(data)
    base = home / ".local/share"
    root = base / "jarvis-monitor"
    keys = home / ".ssh/authorized_keys"
    for directory in (home, home / ".local", base, keys.parent):
        check(directory, True)
    line = line_for(data)
    tag = digest(line)[:16]
    backup = base / (".jarvis-monitor-" + tag + ".before-" + data["action"])
    mode = check(keys)
    files = {"permit.json", "worker.py", "compute_metrics.py"}
    with keys.open("rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        before = stream.read()
        if keys.read_bytes() != before or check(keys) != mode:
            raise ValueError
        matches = [s for s in before.splitlines(keepends=True) if data["key"].encode() in s]
        if matches not in ([], [line]):
            raise ValueError
        existing = os.path.lexists(root)
        if existing:
            if check(root, True) != 0o700 or set(os.listdir(root)) != files:
                raise ValueError
            if any(check(root / name) != 0o600 for name in files):
                raise ValueError
            permit = json.loads((root / "permit.json").read_bytes())
            if (
                permit["line_hash"] != digest(line)
                or permit["binding"] != data["binding"]
                or permit["token_hash"] != data["token_hash"]
            ):
                raise ValueError
        if data["action"] == "revoke":
            replace_keys(keys, mode, before, before.replace(line, b""), backup)
            if existing:
                # Remove only this monitor's files after disabling the key.
                with tempfile.TemporaryDirectory(dir=base) as temp:
                    root.rename(Path(temp) / "retired")
            return
        now = time.time()
        original = base / "jarvis-compute/permit.json"
        check(original.parent, True)
        check(original)
        previous = json.loads(original.read_bytes())
        if (
            not now < data["expires"] <= now + 365 * 86400 + 120
            or previous["profiles"] != ["compression"]
            or previous["expires"] <= now
            or digest(json.dumps(previous, sort_keys=True).encode()) != data["binding"]
        ):
            raise ValueError
        sensor = base64.b64decode(data["sensor"], validate=True)
        worker = base64.b64decode(data["worker"], validate=True)
        permit = dict(
            line_hash=digest(line),
            expires=data["expires"],
            binding=data["binding"],
            token_hash=data["token_hash"],
            sensor_hash=digest(sensor),
        )
        contents = {
            "permit.json": json.dumps(permit).encode(),
            "worker.py": worker,
            "compute_metrics.py": sensor,
        }
        for name in ("worker.py", "compute_metrics.py"):
            compile(contents[name], name, "exec")
        if existing:
            if any((root / k).read_bytes() != raw for k, raw in contents.items()):
                raise ValueError
        else:
            if matches:
                raise ValueError
            with tempfile.TemporaryDirectory(dir=base) as temp:
                for name, raw in contents.items():
                    write(Path(temp) / name, raw)
                os.rename(temp, root)
        if not matches:
            after = before + (b"\n" if before and not before.endswith(b"\n") else b"") + line
            replace_keys(keys, mode, before, after, backup)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        raw = sys.stdin.buffer.read(131073)
        if len(raw) > 131072:
            raise ValueError
        apply(Path.home(), json.loads(raw))
        print("ok")
    except Exception:
        sys.exit(1)
