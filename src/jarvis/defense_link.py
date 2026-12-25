"""Read-only main-route observations. No peer discovery or reachability tests.

The two rates are bytes per second, not bits. Discards and errors are absolute
increments over the sample interval. Nothing here identifies a remote system.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from pathlib import Path

from .defense_signals import _read

_SYS_NET = Path("/sys/class/net")
_IP = "/usr/bin/ip" if Path("/usr/bin/ip").is_file() else "/usr/sbin/ip"
_NM = ("/usr/bin/nmcli", "-t", "--wait", "1")
_ACTIVE = (*_NM, "-f", "TYPE,DEVICE,ACTIVE-PATH", "connection", "show", "--active")
_APATH = re.compile(rb"/org/freedesktop/NetworkManager/ActiveConnection/([0-9]{1,10})")
_IFACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}", re.ASCII)
_SECURITY = {
    b"none": "open-or-wep",
    b"ieee8021x": "wep",
    b"sae": "sae",
    b"owe": "owe",
    b"wpa-psk": "wpa-personal",
    b"wpa-eap": "wpa-enterprise",
    b"wpa-eap-suite-b-192": "wpa-enterprise",
}
_STATS = ("rx_bytes", "tx_bytes", "rx_errors", "tx_errors", "rx_dropped", "tx_dropped")
_MAX_GAP = 90


def _default(family):
    # Ask the kernel only for the default entry. "show" does not transmit packets.
    raw = _read((_IP, "-j", family, "route", "show", "table", "main", "exact", "default"))
    if raw is None or len(raw) > 32768:
        return None, None
    try:
        rows = json.loads(raw)
    except (ValueError, RecursionError):
        return None, None
    if not isinstance(rows, list):
        return None, None
    candidates = []
    for row in rows:
        if not isinstance(row, dict) or row.get("dst") != "default":
            return None, None
        if row.get("type", "unicast") != "unicast":
            continue
        flags = row.get("flags", [])
        if not isinstance(flags, list):
            return None, None
        if "linkdown" in flags or "dead" in flags:
            continue
        metric = row.get("metric", 0)
        if type(metric) is not int or not 0 <= metric < 2**32:
            return None, None
        device = row.get("dev")
        if device == "lo":
            continue
        # Multipath, unusual or unsafe device names must not select a sysfs path.
        if not isinstance(device, str) or not _IFACE.fullmatch(device) or "nexthops" in row:
            device = None
        candidates.append((metric, device))
    if not candidates:
        return False, None
    best = min(m for m, _ in candidates)
    devices = {dev for m, dev in candidates if m == best}
    return True, devices.pop() if len(devices) == 1 else None


def _primary():
    v4, name = _default("-4")
    if v4:
        return True, name
    v6, name = _default("-6")
    if v6:
        return True, name if v4 is False else None
    return (False if v4 is False and v6 is False else None), None


def _profile(name):
    # Ask only for connection type, local interface and ephemeral active path.
    # A changing identifier is used in memory for comparison and never exported.
    raw = _read(_ACTIVE)
    if raw is None or len(raw) > 16384:
        return None, None, None
    entries = [line.split(b":") for line in raw.splitlines()]
    matching = [fields for fields in entries if len(fields) == 3 and fields[1] == name.encode()]
    if len(matching) != 1:
        return None, None, None
    kind, _, path = matching[0]
    match = _APATH.fullmatch(path)
    if not kind or not match:
        return None, None, None
    if kind in {b"ethernet", b"802-3-ethernet"}:
        return "ethernet", None, path
    if kind in {b"vpn", b"wireguard"}:
        return "vpn", None, path
    if kind not in {b"wifi", b"802-11-wireless"}:
        return "other", None, path
    # Only a validated, numeric D-Bus active connection number can be used.
    # This is the profile's key management, not proof of negotiated encryption.
    value = _read(
        (
            *_NM,
            "-g",
            "802-11-wireless-security.key-mgmt",
            "connection",
            "show",
            "--active",
            "apath",
            match[1].decode("ascii"),
        )
    )
    security = _SECURITY.get(value.removesuffix(b"\n")) if value else None
    return "wifi", security, path


def _number(path):
    try:
        with path.open("rb") as f:
            raw = f.read(22).removesuffix(b"\n")
    except OSError:
        return None
    if len(raw) <= 20 and raw.isdigit() and int(raw) < 2**64:
        return int(raw)
    return None


def _deltas(before, after, seconds):
    if not 1 <= seconds <= _MAX_GAP:
        return {}
    changes = [y - x if None not in (x, y) else None for x, y in zip(before, after)]
    if any(n is not None and n < 0 for n in changes):
        return {}  # counter reset or interface replacement
    rx, tx, rx_e, tx_e, rx_d, tx_d = changes
    result = {
        "rx_bps": round(rx / seconds) if rx is not None else None,
        "tx_bps": round(tx / seconds) if tx is not None else None,
        "errors": rx_e + tx_e if None not in (rx_e, tx_e) else None,
        "drops": rx_d + tx_d if None not in (rx_d, tx_d) else None,
    }
    if any(n is not None for n in result.values()):
        result["interval_s"] = round(seconds)
    return result


class Link:
    """One in-memory baseline per application. Only a generic category and counts escape."""

    def __init__(self):
        self._key = secrets.token_bytes(16)
        self._lock = threading.Lock()
        self._previous = None

    def _tag(self, data):
        return hashlib.blake2s(data, key=self._key, digest_size=16).digest()

    def sample(self):
        with self._lock:
            present, name = _primary()
            result = dict(
                default_route=present,
                link_type=None,
                wifi_security=None,
                link_changed=None,
                rx_bps=None,
                tx_bps=None,
                errors=None,
                drops=None,
                interval_s=None,
            )
            before, self._previous = self._previous, None
            if not name:
                return result
            device = _SYS_NET / name
            index = _number(device / "ifindex")
            kind, security, path = _profile(name)
            counters = tuple(_number(device / "statistics" / field) for field in _STATS)
            now = time.monotonic()
            if not index or index != _number(device / "ifindex"):
                return result
            result.update(link_type=kind, wifi_security=security)
            tag = self._tag(f"{name}:{index}".encode())
            profile = self._tag(path) if path is not None else None
            self._previous = now, tag, profile, counters
            if before is not None:
                last, old_tag, old_profile, previous = before
                elapsed = now - last
                if 0 <= elapsed <= _MAX_GAP:
                    if tag != old_tag or (old_profile and profile and profile != old_profile):
                        result["link_changed"] = True
                    elif profile == old_profile:
                        result["link_changed"] = False
                        result.update(_deltas(previous, counters, elapsed))
            return result
