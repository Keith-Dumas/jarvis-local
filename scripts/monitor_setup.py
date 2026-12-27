#!/usr/bin/env python3
"""Pair, check or revoke a separate one-year, hardware-only Linux worker key."""

import argparse
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import secrets
import shlex
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from jarvis import compute_nodes as nodes  # noqa: E402
from jarvis import monitor_nodes as monitor  # noqa: E402
from jarvis import quick_pc  # noqa: E402

DEPLOY = PROJECT / "deploy/monitor"
FILES = {"monitor.json", "known_hosts", "key", "key.pub", "ready"}


def stage(home, item, token, source):
    """Persist the new credential before any remote change. Retries reuse the same key."""
    name = item["id"]
    base = monitor.folder(home, name)
    hosts = home / "compute-hub/devices" / name / "known_hosts"
    with tempfile.TemporaryDirectory(dir=base.parent) as temp:
        folder = Path(temp)
        subprocess.run(
            [
                "/usr/bin/ssh-keygen",
                "-q",
                "-t",
                "ed25519",
                "-N",
                "",
                "-C",
                "jarvis-monitor",
                "-f",
                str(folder / "key"),
            ],
            check=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )
        (folder / "key.pub").chmod(0o600)
        data = dict(
            target=item["target"],
            pin=item["quick_pin"],
            source_key=item["quick_key"],
            identity=quick_pc._identity(folder),
            from_ip=source,
            expires=int(time.time()) + 365 * 86400,
            token=secrets.token_hex(32),
            binding=monitor.binding(item, token),
        )
        quick_pc._save(folder / "monitor.json", json.dumps(data).encode())
        quick_pc._save(folder / "known_hosts", quick_pc._private_file(hosts))
        quick_pc.pin_options(folder / "known_hosts", item["target"], expected=item["quick_pin"])
        if os.path.lexists(base):
            raise ValueError("A monitor key already exists.")
        folder.rename(base)


def transfer(home, name, data, action, socket):
    base = monitor.folder(home, name)
    options = nodes.ssh_target(home, data["target"])
    user, address = data["target"].split("@")
    if options[0].startswith("-oHostName="):
        address = options[0].split("=", 1)[1]
    hosts = base / "known_hosts"
    pins = quick_pc.pin_options(hosts, data["target"], expected=data["pin"])
    key = " ".join(quick_pc._private_file(base / "key.pub").decode().split()[:2])
    quick_pc.fingerprint(key)
    # No private key or raw token goes through the setup login. In particular
    # ControlMaster may point at another PC. The installer also checks the
    # actual login, local SSH host key and receiving IP before touching files.
    payload = dict(
        action=action,
        destination=f"{user}@{address}",
        host_key=quick_pc._private_file(hosts).decode().strip().split(" ", 1)[1],
        from_ip=data["from_ip"],
        key=key,
        expires=data["expires"],
        token_hash=hashlib.sha256(data["token"].encode()).hexdigest(),
        binding=data["binding"],
    )
    if action == "install":
        payload["worker"] = base64.b64encode((DEPLOY / "worker.py").read_bytes()).decode()
        payload["sensor"] = base64.b64encode(
            (PROJECT / "src/jarvis/compute_metrics.py").read_bytes()
        ).decode()
    args = [*nodes.SSH, *pins]
    if socket:
        st = socket.lstat()
        nodes.private(socket.parent, True)
        if (
            socket.resolve(strict=True) != socket
            or not stat.S_ISSOCK(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_mode & 0o077
            or "%" in str(socket)
        ):
            raise ValueError("Use a private SSH master socket.")
        args += [
            "-S",
            str(socket),
            "-oProxyCommand=/bin/false",
            "-oIdentityFile=none",
            "-oIdentityAgent=none",
        ]
    code = (DEPLOY / "install.py").read_text()
    result = subprocess.run(
        [*args, *options, "/usr/bin/python3 -I -B -c " + shlex.quote(code)],
        input=json.dumps(payload).encode(),
        timeout=20,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    if result.returncode or result.stdout.strip() != b"ok":
        raise ValueError("Setup unconfirmed. Check the pinned login and retry the same action.")


def verify(home, item):
    reg = monitor.registration(home, item)
    if not reg or "drives" not in monitor.snapshot(home, item, reg[0], threading.Event()):
        raise ValueError("No verified monitoring sample. Check the pairing and the remote key.")


@contextlib.contextmanager
def _exclusive(folder):
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def run(home, name, action, socket=None, source=None):
    base = monitor.folder(home, name)
    nodes.private(home, True)
    if action == "install":
        base.parent.mkdir(mode=0o700, exist_ok=True)
    if action == "revoke" and not os.path.lexists(base):
        return
    nodes.private(base.parent, True)
    with _exclusive(base.parent):
        if action == "revoke":
            data = monitor.read(home, name)
            if not set(os.listdir(base)) <= FILES:
                raise ValueError("Unexpected local monitor files.")
            (base / "ready").unlink(missing_ok=True)
            transfer(home, name, data, action, socket)
            with tempfile.TemporaryDirectory(dir=base.parent) as temp:
                base.rename(Path(temp) / "retired")
            return
        item, stamp, token = nodes._load(home / "compute-hub", name)
        if not item["enabled"] or "quick_pin" not in item:
            raise ValueError("Choose an enabled Quick Compute PC.")
        if action == "check":
            return verify(home, item)
        if action != "install" or item["expires"] <= time.time():
            raise ValueError("Installation requires an active pairing.")
        if source:
            nodes.check_target("hub@" + source)
        if not os.path.lexists(base):
            stage(home, item, token, source)
        data = monitor.read(home, name)
        if (
            data["target"] != item["target"]
            or data["pin"] != item["quick_pin"]
            or data["source_key"] != item["quick_key"]
            or data["binding"] != monitor.binding(item, token)
            or source
            and data["from_ip"] != source
        ):
            raise ValueError("Different monitor pairing. Revoke the old key first.")
        nodes.grant(home / "compute-hub", item, stamp)
        transfer(home, name, data, action, socket)
        nodes.grant(home / "compute-hub", item, stamp)
        new = not os.path.lexists(base / "ready")
        if new:
            quick_pc._save(base / "ready", b"")
        try:
            verify(home, item)
        except Exception:
            if new:
                (base / "ready").unlink(missing_ok=True)
            raise


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "check", "revoke"])
    parser.add_argument("name", help="Registered Quick Compute PC name")
    parser.add_argument("--socket", type=Path, help="Private operator SSH control socket")
    parser.add_argument("--from-ip", help="Restrict the new key to this laptop's fixed LAN IPv4")
    args = parser.parse_args()
    home = Path(os.getenv("JARVIS_HOME", "~/.local/share/jarvis")).expanduser().resolve()
    try:
        run(home, args.name, args.action, args.socket, args.from_ip)
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError, RecursionError):
        parser.exit(
            1,
            "Monitor setup unconfirmed. Verify pairing and login, then retry. "
            "Use revoke to cancel a pending install.\n",
        )
    print("Monitor key revoked." if args.action == "revoke" else "Read-only hardware check passed.")


if __name__ == "__main__":
    main()
