"""Private, expiring Compute registrations. Only the setup CLI can enroll a machine."""

import ipaddress
import json
import os
import re
import selectors
import stat
import subprocess
import threading
import time
from pathlib import Path

from .streaming import Cancelled

MAX_WORKERS = 8
_NETWORKS = tuple(
    ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
SSH = [
    "/usr/bin/ssh",
    "-F",
    "/dev/null",
    "-T",
    "-oBatchMode=yes",
    "-oStrictHostKeyChecking=yes",
    "-oUpdateHostKeys=no",
    "-oConnectTimeout=4",
    "-oClearAllForwardings=yes",
    "-oForwardAgent=no",
    "-oServerAliveInterval=5",
    "-oServerAliveCountMax=1",
]


def valid_name(name):
    return (
        isinstance(name, str)
        and name not in ("local", "host")
        and bool(re.fullmatch("[a-z][a-z0-9_-]{0,25}", name))
    )


def check_target(target):
    if not isinstance(target, str) or not re.fullmatch(
        r"[a-z_][a-z0-9_-]{0,31}@[0-9.]{7,15}", target
    ):
        raise ValueError("Use user@private-IPv4")
    host = ipaddress.IPv4Address(target.split("@")[1])
    if not any(host in network for network in _NETWORKS):
        raise ValueError("Compute is limited to private networks")
    return target


def private(path, folder=False):
    s = path.lstat()
    if (
        not (stat.S_ISDIR if folder else stat.S_ISREG)(s.st_mode)
        or s.st_uid != os.getuid()
        or s.st_mode & 0o7077
        or not folder
        and (s.st_nlink != 1 or s.st_size > 8192)
    ):
        raise ValueError("Check private Compute permissions")
    return s.st_dev, s.st_ino, s.st_ctime_ns, s.st_size


def _stamp(root, name):
    if not valid_name(name):
        raise ValueError("Invalid Compute name")
    private(root, True)
    private(root / "devices", True)
    base = root / "devices" / name
    return private(base, True), private(base / "device.json"), private(base / "key")


def _load(root, name):
    stamp = _stamp(root, name)
    base = root / "devices" / name
    doc = json.loads((base / "device.json").read_bytes())
    if (
        type(doc) is not dict
        or set(doc) != {"id", "target", "label", "expires", "token", "profiles"}
        or doc["id"] != name
        or type(doc["expires"]) is not int
        or not 0 < doc["expires"] < 4102444800
        or doc["profiles"]
        not in (
            ["compression"],
            ["compression", "randomx"],
            ["compression", "gpu-copy"],
            ["compression", "randomx", "gpu-copy"],
        )
        or not isinstance(doc["label"], str)
        or not doc["label"].isprintable()
        or not 1 <= len(doc["label"]) <= 64
        or type(doc["token"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", doc["token"])
    ):
        raise ValueError("Invalid Compute record")
    check_target(doc["target"])
    token = doc.pop("token")
    try:
        private(base / "paused")
        doc["enabled"] = False
    except FileNotFoundError:
        doc["enabled"] = True
    if _stamp(root, name) != stamp:
        raise ValueError("Registration changed")
    return doc, stamp, token


def grant(root, item, stamp):
    current, revision, token = _load(root, item["id"])
    if (
        current != item
        or revision != stamp
        or not current["enabled"]
        or current["expires"] <= time.time()
    ):
        raise ValueError("Compute permission changed")
    return dict(token=token, expires=item["expires"], profiles=item["profiles"])


class Registry:
    def __init__(self, settings):
        self.root = Path(settings.home) / "compute-hub"
        self.lock = threading.Lock()

    def _read(self, name, *, with_stamp=False):
        try:
            item, stamp, _ = _load(self.root, name)
        except (KeyError, OSError, ValueError, TypeError, RecursionError):
            raise ValueError("Missing or invalid Compute device") from None
        return (item, stamp) if with_stamp else item

    def _snapshots(self):
        rows = []
        try:
            private(self.root, True)
            private(self.root / "devices", True)
            devices = sorted((self.root / "devices").iterdir())
        except (OSError, ValueError):
            return []
        for path in devices:
            try:
                rows.append(self._read(path.name, with_stamp=True))
            except ValueError:
                continue
            if len(rows) >= MAX_WORKERS:
                break
        return rows

    def _current(self, item, stamp):
        try:
            return item["expires"] > time.time() and self._read(item["id"], with_stamp=True) == (
                item,
                stamp,
            )
        except (ValueError, OSError):
            return False

    def enable(self, name, enabled):
        with self.lock:
            item = self._read(name)
            if type(enabled) is not bool or enabled and item["expires"] <= time.time():
                raise ValueError("Check Compute permission and expiry")
            if enabled == item["enabled"]:
                return
            path = self.root / "devices" / name / "paused"
            try:
                if enabled:
                    path.unlink()
                else:
                    path.touch(mode=0o600, exist_ok=False)
            except OSError:
                raise ValueError("Could not update the Compute device") from None


def exchange(root, item, request, cancel, timeout):
    """Use only the device's restricted key. Bound both the response size and elapsed time."""
    if not item["enabled"] or item["expires"] <= time.time():
        raise ValueError("Device expired or paused")
    _stamp(root, item["id"])
    if request != {"type": "telemetry"} and request.get("type") != "offline_trial":
        raise ValueError("Unsupported Compute operation")
    if cancel.is_set():
        raise Cancelled("Compute stopped")
    raw = json.dumps(request).encode() + b"\n"
    if len(raw) > 1024:
        raise ValueError("Oversized Compute request")
    args = [
        *SSH,
        "-oIdentitiesOnly=yes",
        "-oIdentityAgent=none",
        "-i",
        str(root / "devices" / item["id"] / "key"),
        check_target(item["target"]),
    ]
    end = time.monotonic() + timeout
    response = bytearray()
    with subprocess.Popen(
        args,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
    ) as proc:
        try:
            proc.stdin.write(raw)
            proc.stdin.close()
            with selectors.DefaultSelector() as poll:
                poll.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    if cancel.is_set():
                        raise Cancelled("Compute stopped")
                    if time.monotonic() >= end or item["expires"] <= time.time():
                        raise ValueError("Compute timed out")
                    if not poll.select(0.15):
                        continue
                    chunk = os.read(proc.stdout.fileno(), 8192)
                    if not chunk:
                        break
                    response.extend(chunk)
                    if len(response) > 16384:
                        raise ValueError("Oversized Compute reply")
            if proc.wait(timeout=max(0.01, end - time.monotonic())):
                raise ValueError("Could not reach Compute device")
        finally:
            if proc.poll() is None:
                proc.kill()
    value = json.loads(response)
    if type(value) is not dict or "error" in value:
        raise ValueError("Compute device refused request")
    return value, len(raw), len(response)
