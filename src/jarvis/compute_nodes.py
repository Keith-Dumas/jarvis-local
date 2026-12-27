"""Private, expiring Compute registrations. Quick kits use an isolated host-key pin."""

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


def _routes(home):
    """Optional local transport overrides. Registrations and SSH trust stay on the old IP."""
    path = Path(home) / "ssh-routes.json"
    try:
        before = private(path)
    except FileNotFoundError:
        return {}
    with open(
        path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
    ) as f:
        raw = f.read(8193)
    if len(raw) > 8192 or private(path) != before:
        raise ValueError("SSH routes changed while reading")

    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("Duplicate SSH route")
        return dict(pairs)

    try:
        routes = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise ValueError("Invalid private SSH routes") from None
    if type(routes) is not dict or len(routes) > 32:
        raise ValueError("Invalid private SSH routes")
    # One PC can have separate, explicitly registered AI and document accounts.
    # Only an identical old → new pair may repeat. Neither end can be reused
    # to redirect a different PC or to build a chain.
    moves = {}
    destinations = set()
    for source, address in routes.items():
        user, old = check_target(source).split("@")
        if type(address) is not str:
            raise ValueError("Use a private IPv4 address for the SSH route")
        check_target(f"{user}@{address}")
        if moves.get(old) == address:
            continue
        if (
            old == address
            or old in moves
            or old in destinations
            or address in moves
            or address in destinations
        ):
            raise ValueError("Overlapping SSH routes")
        moves[old] = address
        destinations.add(address)
    return routes


def ssh_target(home, target):
    """Route exactly one SSH connection. Never replay operations or accept a new host key."""
    check_target(target)
    routes = _routes(home)
    old = target.split("@")[1]
    if target in routes:
        return [f"-oHostName={routes[target]}", f"-oHostKeyAlias={old}", target]
    if old in routes.values() or any(key.split("@")[1] == old for key in routes):
        raise ValueError("Use the original registered account for this routed PC")
    return [target]


def check_new_target(home, target):
    if ssh_target(home, target) != [target]:
        raise ValueError("PC already has a private SSH route. Use its existing registration.")
    return target


def _stamp(root, name):
    if not valid_name(name):
        raise ValueError("Invalid Compute name")
    private(root, True)
    private(root / "devices", True)
    base = root / "devices" / name
    stamp = private(base, True), private(base / "device.json"), private(base / "key")
    try:
        return (*stamp, private(base / "known_hosts"))
    except FileNotFoundError:
        return stamp


def role_held(root, name):
    """An unconfirmed handover prevents scheduling even after a hub restart."""
    if not valid_name(name):
        raise ValueError("Invalid Compute name")
    try:
        (root / "roles" / (name + ".state")).lstat()
    except FileNotFoundError:
        return False
    except OSError:
        pass
    return True


def _load(root, name):
    return read_registration(
        root,
        name,
        (
            ["compression"],
            ["compression", "randomx"],
            ["compression", "gpu-copy"],
            ["compression", "randomx", "gpu-copy"],
        ),
    )


def read_registration(root, name, allowed_profiles):
    """Share the private-file checks, never the profile or key grants."""
    stamp = _stamp(root, name)
    base = root / "devices" / name
    doc = json.loads((base / "device.json").read_bytes())
    expected = {"id", "target", "label", "expires", "token", "profiles"}
    if len(stamp) == 4:
        expected.update(("quick_pin", "quick_key"))
    if (
        type(doc) is not dict
        or set(doc) != expected
        or doc["id"] != name
        or type(doc["expires"]) is not int
        or not 0 < doc["expires"] < 4102444800
        or doc["profiles"] not in allowed_profiles
        or not isinstance(doc["label"], str)
        or not doc["label"].isprintable()
        or not 1 <= len(doc["label"]) <= 64
        or type(doc["token"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", doc["token"])
    ):
        raise ValueError("Invalid Compute record")
    check_target(doc["target"])
    if "quick_pin" in doc:
        from .quick_pc import _identity, pin_options

        if (
            not isinstance(doc["quick_pin"], str)
            or doc["profiles"] not in (["compression"], ["document-audit"])
            or doc["quick_key"] != _identity(base)
        ):
            raise ValueError("Unexpected quick helper registration")
        pin_options(base / "known_hosts", doc["target"], expected=doc["quick_pin"])
    token = doc.pop("token")
    try:
        private(base / "paused")
        doc["enabled"] = False
    except FileNotFoundError:
        doc["enabled"] = not role_held(root, name)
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

    def enable(self, name, enabled, *, monitoring_only=False):
        with self.lock:
            item = self._read(name)
            if type(enabled) is not bool:
                raise ValueError("Check Compute permission and expiry")
            if monitoring_only:
                from . import monitor_nodes

                # Removing a pause can restore visibility only. Grant, exchange and
                # the remote worker still reject all jobs after their expiry.
                if item["expires"] > time.time() or not monitor_nodes.registration(
                    self.root.parent, item
                ):
                    raise ValueError("Check Compute permission and expiry")
            elif enabled and item["expires"] <= time.time():
                raise ValueError("Check Compute permission and expiry")
            if role_held(self.root, name):
                raise ValueError("Return the PC to Compute before changing its pause setting.")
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
    switch = request.get("type") == "role_switch"
    reading = request.get("type") == "ai_telemetry"
    if reading:
        from .compute_roles import telemetry_pair

        pair = telemetry_pair(root, item)
        if not pair or request != {"type": "ai_telemetry", "token": pair.token}:
            raise ValueError("Invalid AI hardware request")
    if switch:
        # Authenticated role control has its own grant. It can restore a paused
        # worker, but cannot send a trial, telemetry or any arbitrary command.
        if (
            set(request) != {"type", "role", "token", "issued", "nonce"}
            or request["role"] not in ("ai", "compute")
            or type(request["issued"]) is not int
            or not isinstance(request["nonce"], str)
            or not re.fullmatch("[0-9a-f]{32}", request["nonce"])
            or not isinstance(request["token"], str)
            or not re.fullmatch("[0-9a-f]{64}", request["token"])
            or not role_held(root, item["id"])
            or _load(root, item["id"])[0] != item
        ):
            raise ValueError("Invalid role request")
    if (not (switch or reading) and not item["enabled"]) or item["expires"] <= time.time():
        raise ValueError("Device expired or paused")
    pins = []
    if len(_stamp(root, item["id"])) == 4 or "quick_pin" in item:
        from .quick_pc import pin_options

        if _load(root, item["id"])[0] != item:
            raise ValueError("Quick helper pairing changed")
        pins = pin_options(
            root / "devices" / item["id"] / "known_hosts",
            item["target"],
            expected=item["quick_pin"],
        )
    if request != {"type": "telemetry"} and request.get("type") not in (
        "offline_trial",
        "role_switch",
        "ai_telemetry",
    ):
        raise ValueError("Unsupported Compute operation")
    if cancel.is_set():
        raise Cancelled("Compute stopped")
    raw = json.dumps(request).encode() + b"\n"
    if len(raw) > 1024:
        raise ValueError("Oversized Compute request")
    args = [
        *SSH,
        *pins,
        "-oIdentitiesOnly=yes",
        "-oIdentityAgent=none",
        "-i",
        str(root / "devices" / item["id"] / "key"),
        *ssh_target(root.parent, item["target"]),
    ]
    response = _wire(args, raw, cancel, timeout, item["expires"])
    value = json.loads(response)
    if reading and (cancel.is_set() or telemetry_pair(root, item) != pair):
        raise ValueError("AI permission changed")
    if type(value) is not dict or "error" in value:
        raise ValueError("Compute device refused request")
    return value, len(raw), len(response)


def _wire(args, raw, cancel, timeout, expires):
    """Bound a single forced-command request, including its SSH handshake."""
    if len(raw) > 1024 or expires <= time.time() or cancel.is_set():
        raise ValueError("Invalid Compute request")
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
                    if time.monotonic() >= end or expires <= time.time():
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
    return bytes(response)
