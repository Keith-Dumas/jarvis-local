"""Read existing SSH sign-in events from this host's system journal.

Only bounded categories, a timestamp and an optional source tag leave this module. A tag
can group attempts behind one address. It cannot identify a person or device.
"""

from __future__ import annotations

import hmac
import ipaddress
import re
import time

from . import defense_signals

_COMM = ("sshd", "sshd-session", "sshd-auth")
_WINDOW_US = 15 * 60 * 1_000_000
# JSON mode includes journald's __REALTIME_TIMESTAMP automatically. Explicitly
# request the trusted credential fields so we can check them again after parsing.
_QUERY = (
    "/usr/bin/journalctl",
    "--system",
    "--no-pager",
    "--since=-15min",
    "--until=now",
    "--output=json",
    "--output-fields=MESSAGE,_UID,_COMM",
    f"--lines={defense_signals._MAX_EVENTS + 1}",
    "_UID=0",
    *(f"_COMM={name}" for name in _COMM),
)
_ORIGIN = re.compile(
    r"(?:invalid user )?\S{1,256} from ([a-fA-F0-9.:]{2,45}) port "
    r"([1-9][0-9]{0,4}) ssh2(?:\Z|: | \[preauth\]\Z)"
)
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")


_PRIVATE = tuple(
    ipaddress.ip_network(cidr)
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)
_METHODS = {"password", "publickey", "keyboard-interactive", "hostbased", "gssapi-with-mic"}


def _scope(address):
    # Scope describes the address in the local journal, never the location of a person.
    if address.is_loopback:
        return "loopback"
    if address.is_link_local:
        return "link"
    if any(address in net for net in _PRIVATE):
        return "private"
    if address.is_global and not address.is_reserved:
        return "global"
    return "other"


def _source(key: bytes, details: str) -> tuple[str | None, str | None]:
    # Usernames and key comments are not trusted. Avoid taking an embedded
    # address from an ambiguous, multiline or nonstandard message.
    if details.count(" from ") != 1 or _CONTROLS.search(details):
        return None, None
    match = _ORIGIN.match(details)
    if not match or int(match[2]) > 65535:
        return None, None
    try:
        address = ipaddress.ip_address(match[1])
    except ValueError:
        return None, None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if address.is_multicast or address.is_unspecified or str(address) == "255.255.255.255":
        return None, None
    return hmac.digest(key, str(address).encode("ascii"), "sha256").hex()[:12], _scope(address)


def collect(key: bytes) -> list[dict[str, str | int | None]] | None:
    """Return oldest-first sign-ins or None for incomplete/unreliable coverage.

    Use a private random key with at least 128 bits. No keys, original records
    or identifiers are stored here. An empty list means no recognized entries
    were visible in the readable window.
    """
    if type(key) is not bytes or not 16 <= len(key) <= 128:
        return None
    start = time.time_ns() // 1000
    raw = defense_signals._read(_QUERY)
    latest = time.time_ns() // 1000
    if latest < start:
        return None
    events = []
    try:
        for row in defense_signals._journal(raw):
            if row.get("_UID") != "0" or row.get("_COMM") not in _COMM:
                return None
            stamp = row.get("__REALTIME_TIMESTAMP")
            message = row["MESSAGE"]
            if type(stamp) is not str or not re.fullmatch("[0-9]{1,20}", stamp):
                return None
            when = int(stamp)
            if not start - _WINDOW_US <= when <= latest:
                return None
            match = defense_signals._AUTH.match(message)
            if match:
                tag, scope = _source(key, message[match.end() :])
                method = match[2].partition("/")[0]
                events.append(
                    (
                        when,
                        {
                            "time": when // 1_000_000,
                            "outcome": match[1].lower(),
                            "source": tag,
                            "scope": scope,
                            "method": method if method in _METHODS else "other",
                        },
                    )
                )
    except (ValueError, RecursionError, OverflowError):
        return None
    events.sort(key=lambda event: event[0])
    return [row for _, row in events]
