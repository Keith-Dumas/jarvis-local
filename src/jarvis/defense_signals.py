"""Passive indicators for this Linux host. Only aggregate counts leave this module."""

from __future__ import annotations

import io
import json
import os
import re
import selectors
import subprocess
import time
from pathlib import Path

from . import compute_metrics

_SNMP = Path("/proc/net/snmp")
_MAX_BYTES = 256 * 1024
_MAX_EVENTS = 1000
_TIMEOUT = 1.1
# The journal's underscore fields are supplied by journald. Multiple _COMM
# values cover older OpenSSH and newer split services, each restricted to root.
_SSH = (
    "/usr/bin/journalctl",
    "--system",
    "--no-pager",
    "--since=-15min",
    "--until=now",
    "--output=json",
    "--output-fields=MESSAGE",
    f"--lines={_MAX_EVENTS + 1}",
    "_UID=0",
    "_COMM=sshd",
    "_COMM=sshd-session",
    "_COMM=sshd-auth",
)
_SESSIONS = (
    "/usr/bin/loginctl",
    "--no-pager",
    "--no-ask-password",
    "--json=short",
    "list-sessions",
)
_AUTH = re.compile(r"^(Failed|Accepted) ([a-zA-Z0-9_./@+-]{1,128}) for ")


def _read(args: tuple[str, ...]) -> bytes | None:
    """Capture bounded JSON in memory. Any diagnostic may mean incomplete access."""
    deadline = time.monotonic() + _TIMEOUT
    try:
        with subprocess.Popen(
            args,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "SYSTEMD_COLORS": "0"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as proc:
            try:
                out = bytearray()
                with selectors.DefaultSelector() as poll:
                    poll.register(proc.stdout, selectors.EVENT_READ)
                    poll.register(proc.stderr, selectors.EVENT_READ)
                    while poll.get_map():
                        left = deadline - time.monotonic()
                        if left <= 0:
                            return None
                        for key, _ in poll.select(left):
                            block = os.read(key.fd, 16384)
                            if not block:
                                poll.unregister(key.fd)
                            elif key.fileobj is proc.stderr or len(out) + len(block) > _MAX_BYTES:
                                return None
                            else:
                                out.extend(block)
                if proc.wait(timeout=max(0, deadline - time.monotonic())) == 0:
                    return bytes(out)
            finally:
                if proc.poll() is None:
                    proc.kill()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _unique(pairs):
    fields = {}
    for name, value in pairs:
        if name in fields:
            raise ValueError("Repeated local status field.")
        fields[name] = value
    return fields


def _journal(raw: bytes | None):
    """Use identical bounded newline framing for the dashboard and timeline."""
    if (
        type(raw) is not bytes
        or len(raw) > _MAX_BYTES
        or raw.count(b"\n") > _MAX_EVENTS
        or (raw and not raw.endswith(b"\n"))
    ):
        raise ValueError("Incomplete local journal.")
    for line in io.BytesIO(raw):
        row = json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
        if type(row) is not dict or type(row.get("MESSAGE")) is not str:
            raise ValueError("Unreadable journal entry.")
        yield row


def _ssh() -> tuple[int | None, int | None]:
    failed = accepted = 0
    try:
        for entry in _journal(_read(_SSH)):
            match = _AUTH.match(entry["MESSAGE"])
            if match:
                if match[1] == "Failed":
                    failed += 1
                else:
                    accepted += 1
    except (ValueError, RecursionError):
        return None, None
    return failed, accepted


def _sessions() -> int | None:
    raw = _read(_SESSIONS)
    if type(raw) is not bytes or len(raw) > _MAX_BYTES:
        return None
    try:
        rows = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return None
    if type(rows) is not list:
        return None
    seen = set()
    for row in rows:
        session = row.get("session") if type(row) is dict else None
        if not (
            (type(session) is str and session.strip()) or (type(session) is int and session >= 0)
        ):
            return None
        seen.add(str(session))
    return len(rows) if len(seen) == len(rows) else None


def _tcp() -> int | None:
    # Linux CurrEstab includes ESTABLISHED and CLOSE-WAIT, including loopback.
    # No need to enumerate sockets or learn their endpoints.
    try:
        with _SNMP.open("rb") as stream:
            raw = stream.read(32769)
    except OSError:
        return None
    if len(raw) > 32768 or not raw.endswith(b"\n"):
        return None
    rows = [line.split() for line in raw.splitlines() if line.startswith(b"Tcp:")]
    if len(rows) != 2 or len(rows[0]) != len(rows[1]) or rows[0].count(b"CurrEstab") != 1:
        return None
    field = rows[1][rows[0].index(b"CurrEstab")]
    if len(field) <= 10 and field.isdigit() and int(field) < 2**32:
        return int(field)
    return None


def _ram() -> int | None:
    text = compute_metrics._read(compute_metrics._PROC / "meminfo", 4096)
    pairs = re.findall(r"^(MemTotal|MemAvailable):[ \t]+([0-9]{1,16}) kB$", text, re.M)
    if len(pairs) != 2:
        return None
    fields = dict(pairs)
    total = int(fields.get("MemTotal", 0))
    available = int(fields.get("MemAvailable", -1))
    if 0 < total and 0 <= available <= total:
        return round(100 * (total - available) / total)
    return None


def collect() -> dict[str, int | None]:
    """Sample local counts independently. None denotes unavailable or incomplete.

    SSH counts cover visible OpenSSH authentication events in the last 15
    minutes. Login sessions and current TCP connections are point-in-time
    totals, including ordinary activity. CPU load is sampled across the
    commands (at least 100 ms). RAM use is based on Linux MemAvailable.
    No count is a verdict.
    """
    start = compute_metrics._cpu_time()
    until = time.monotonic() + 0.1
    failed, accepted = _ssh()
    sessions = _sessions()
    cpu = None
    if start:
        time.sleep(max(0, until - time.monotonic()))
        cpu = compute_metrics._load(start, compute_metrics._cpu_time())
    return {
        "ssh_failed": failed,
        "ssh_accepted": accepted,
        "tcp_current": _tcp(),
        "login_sessions": sessions,
        "cpu_pct": None if cpu is None else round(cpu),
        "ram_pct": _ram(),
    }
