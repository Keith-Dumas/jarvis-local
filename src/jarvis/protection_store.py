"""Private defensive preferences, bounded events and opt-in router snapshots."""

from __future__ import annotations

import copy
import csv
import fcntl
import hmac
import io
import json
import os
import re
import secrets
import stat
import time
import unicodedata
from pathlib import Path

from .bounty_cases import _directory

FILE = "protection.json"
_LIMIT = 512 * 1024
_ROUTER_LIMIT = 256 * 1024
_UNSAFE = "Private protection data is unavailable. Check the security folder and file permissions."
_INVALID = "Use a UTF-8 router CSV with a MAC address column and up to 256 devices."
_CHANGED = "The device list changed. Refresh and try again."
STEPS = ("wifi", "admin", "firmware", "remote", "guest")
ALERTS = {
    "jarvis_denied",
    "ssh_burst",
    "ssh_join",
    "ssh_follow",
    "ssh_blind",
    "link_change",
    "weak_wifi",
    "link_errors",
    "link_drops",
    "ufw_off",
    "apparmor_off",
    "restart",
    "old_cache",
    "disk",
    "units",
    "new_devices",
    "peer_attention",
    "sample_error",
}
_HEX = re.compile("[0-9a-f]{64}")
_IDENTIFIER = re.compile(
    r"@|https?://|(?:[0-9a-f]{2}[:-]){5}|(?:[0-9a-f]{4}\.){2}[0-9a-f]{4}|[0-9a-f]{12}"
    r"|(?:\d{1,3}\.){3}|::|(?:[0-9a-f]{1,4}:){7}",
    re.I,
)


def _initial():
    return dict(
        version=1,
        secret=secrets.token_hex(32),
        watch=False,
        seq=0,
        seen=0,
        events=[],
        raised=[],
        checklist={},
        devices=[],
        revision=0,
        imported=0,
    )


def _number(n):
    return type(n) is int and 0 <= n < 2**53


def _label(text):
    # Keep Unicode normalization bounded even for an oversized CSV field.
    if len(text) > 1024:
        return ""
    value = " ".join("".join(c if unicodedata.category(c)[0] != "C" else " " for c in text).split())
    # Some routers copy an address into the alias column. Check the complete
    # alias, including dotted MACs and addresses split by spaces, before clipping.
    if _IDENTIFIER.search(unicodedata.normalize("NFKC", value).replace(" ", "")):
        return ""
    return value[:60].rstrip()


def _validate(data):
    if (
        type(data) is not dict
        or set(data) != set(_initial())
        or type(data["version"]) is not int
        or data["version"] != 1
        or not _HEX.fullmatch(data["secret"])
        or type(data["watch"]) is not bool
        or not all(_number(data[k]) for k in ("seq", "seen", "revision", "imported"))
        or data["seen"] > data["seq"]
        or type(data["checklist"]) is not dict
        or not all(k in STEPS and _number(v) for k, v in data["checklist"].items())
        or type(data["raised"]) is not list
        or not set(data["raised"]) <= ALERTS
        or len(set(data["raised"])) != len(data["raised"])
        or type(data["events"]) is not list
        or len(data["events"]) > 64
        or type(data["devices"]) is not list
        or len(data["devices"]) > 512
    ):
        raise ValueError
    last_id = data["seq"] + 1
    for row in data["events"]:
        if (
            type(row) is not dict
            or set(row) != {"id", "time", "code"}
            or not _number(row["id"])
            or not 0 < row["id"] < last_id
            or not _number(row["time"])
            or row["code"] not in ALERTS
        ):
            raise ValueError
        last_id = row["id"]
    keys = set()
    for row in data["devices"]:
        if (
            type(row) is not dict
            or set(row) != {"key", "name", "suffix", "known", "last_seen", "listed"}
            or not _HEX.fullmatch(row["key"])
            or row["key"] in keys
            or not row["name"]
            or row["name"] != _label(row["name"])
            or not re.fullmatch(r"[A-F0-9]{2}:[A-F0-9]{2}", row["suffix"])
            or type(row["known"]) is not bool
            or type(row["listed"]) is not bool
            or not _number(row["last_seen"])
        ):
            raise ValueError
        keys.add(row["key"])
    return data


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError(_UNSAFE)
    return fields


def _read(folder):
    try:
        fd = os.open(FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or not 0 < info.st_size <= _LIMIT
        ):
            raise ValueError
        raw = stream.read(_LIMIT + 1)
        if len(raw) != info.st_size or os.fstat(fd).st_ctime_ns != info.st_ctime_ns:
            raise ValueError(_UNSAFE)
        return _validate(json.loads(raw, object_pairs_hook=_unique))


def _lock(folder):
    # The local action audit briefly shares this directory lock during fsync.
    # Bound waiting and still compare saved state after obtaining the lock.
    for delay in (0.005, 0.01, 0.02, 0.04, 0.08):
        try:
            fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            time.sleep(delay)
    fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)


class Store:
    """Caller serializes mutations. Refuse unsafe paths, stale writes and partial updates."""

    def __init__(self, home):
        self.root = Path(home).absolute() / "security"
        self.error = False
        self.saved = None
        self.data = _initial()
        try:
            if os.path.lexists(self.root):
                with _directory(self.root) as folder:
                    self.saved = _read(folder)
                    if self.saved is not None:
                        self.data = copy.deepcopy(self.saved)
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            self.error = True

    def commit(self, data):
        if self.error:
            raise ValueError(_UNSAFE)
        temp = ".protection-" + secrets.token_hex(16)
        try:
            raw = json.dumps(_validate(data), separators=(",", ":")).encode()
            if len(raw) > _LIMIT:
                raise ValueError
            with _directory(self.root, create=True) as folder:
                _lock(folder)
                if _read(folder) != self.saved:
                    raise ValueError
                fd = os.open(
                    temp, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600, dir_fd=folder
                )
                try:
                    with os.fdopen(fd, "wb") as out:
                        out.write(raw)
                        out.flush()
                        os.fsync(fd)
                    os.replace(temp, FILE, src_dir_fd=folder, dst_dir_fd=folder)
                    os.fsync(folder)
                finally:
                    try:
                        os.unlink(temp, dir_fd=folder)
                    except FileNotFoundError:
                        pass
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            self.error = True
            raise ValueError(_UNSAFE) from None
        self.data = data
        self.saved = copy.deepcopy(data)


def add_event(state, code):
    if code not in ALERTS:
        raise ValueError("Unsupported event")
    state["seq"] += 1
    state["events"] = [
        dict(id=state["seq"], time=int(time.time()), code=code),
        *state["events"][:63],
    ]


def _parse(raw, secret):
    if type(raw) is not str or len(raw) > _ROUTER_LIMIT:
        raise ValueError(_INVALID)
    try:
        if len(raw.encode()) > _ROUTER_LIMIT or "\x00" in raw:
            raise ValueError
        first = raw.lstrip("\ufeff").split("\n", 1)[0]
        sep = max((",", ";", "\t"), key=first.count)
        reader = csv.reader(
            io.StringIO(raw.lstrip("\ufeff"), newline=""), delimiter=sep, strict=True
        )
        head = [re.sub("[^a-z0-9]", "", s.lower()) for s in next(reader)]
        mac = [
            i
            for i, k in enumerate(head)
            if k
            in {"mac", "macaddress", "hardwareaddress", "clientmac", "wifimac", "physicaladdress"}
        ]
        label = next(
            (
                i
                for i, k in enumerate(head)
                if k in {"name", "hostname", "devicename", "clientname", "alias", "device"}
            ),
            None,
        )
        if len(mac) != 1 or len(head) > 80:
            raise ValueError
        items = {}
        for count, row in enumerate(reader):
            if count >= 512:
                raise ValueError
            if not any(x.strip() for x in row):
                continue
            if len(row) != len(head):
                raise ValueError
            val = row[mac[0]].strip().upper()
            if not re.fullmatch(
                r"(?:[0-9A-F]{2}[:-]){5}[0-9A-F]{2}|[0-9A-F]{12}|(?:[0-9A-F]{4}\.){2}[0-9A-F]{4}",
                val,
            ):
                raise ValueError
            compact = re.sub(r"[:.\-]", "", val)
            if int(compact[:2], 16) & 1 or not int(compact, 16):
                raise ValueError
            key = hmac.digest(secret, b"router:" + compact.encode(), "sha256").hex()
            name = _label(row[label]) if label is not None else ""
            items.setdefault(
                key,
                dict(
                    key=key,
                    name=name or "Unnamed device",
                    suffix=compact[-4:-2] + ":" + compact[-2:],
                ),
            )
        if not 1 <= len(items) <= 256:
            raise ValueError
        return items
    except (csv.Error, ValueError, StopIteration, OverflowError):
        raise ValueError(_INVALID) from None


def preview(state, raw):
    items = _parse(raw, bytes.fromhex(state["secret"]))
    old = {r["key"]: r for r in state["devices"]}
    now = int(time.time())
    rows = []
    added = returned = missing = 0
    for key, item in items.items():
        prior = old.get(key)
        added += int(prior is None)
        returned += int(bool(prior and not prior["listed"]))
        rows.append(dict(**item, listed=True, last_seen=now, known=bool(prior and prior["known"])))
    for key, row in old.items():
        if key not in items:
            missing += int(row["listed"])
            # Keep recognized devices across absences and the previous snapshot's departures.
            if row["known"] or row["listed"]:
                rows.append(dict(row, listed=False))
    if len(rows) > 512:
        raise ValueError("Saved inventory full. Unmark retired devices before adding more.")
    return dict(
        revision=state["revision"], devices=rows, added=added, returned=returned, missing=missing
    )


def revise(state, revision):
    if not _number(revision) or revision != state["revision"]:
        raise ValueError(_CHANGED)
    state["revision"] += 1


def recognize(state, revision, key, known):
    if type(known) is not bool or type(key) is not str:
        raise ValueError(_CHANGED)
    row = next((r for r in state["devices"] if r["key"] == key), None)
    if row is None:
        raise ValueError(_CHANGED)
    revise(state, revision)
    row["known"] = known
