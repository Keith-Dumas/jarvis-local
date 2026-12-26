"""Optional public research over a single, pinned, forced-command SSH connection.

This module also loads by file path in the guest relay. Research traffic
is the validated public query and its research budget. No shell, model request,
conversation, credentials, page URLs chosen by a model or local paths are sent.
An unavailable worker returns None for local fallback. Stop always propagates.
The owner build client explicitly opts into a separate pinned identity, input
limit and fixed worker. Guest research never selects a role from the payload.
"""

import base64
import ipaddress
import json
import os
import re
import selectors
import stat
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

_ALIAS = "jarvis-research"
_LAN = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
_MAX_REPLY = 262144
_MAX_INPUT = 65536
_MAX_BUILD_INPUT = 2 * 1024**2 + 32768
# The forced command confirms its installed search provider on this exact
# connection. Never release a query based on a cached or separate probe.
_CONTRACT = {"v": 2, "provider": "duckduckgo"}
_READY = json.dumps({**_CONTRACT, "ready": True}, separators=(",", ":")).encode() + b"\n"


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _private(path, maximum):
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
        or not 0 < info.st_size <= maximum
    ):
        raise ValueError


def _command(*, build=False):
    if build:
        if __package__ != "jarvis":
            raise ValueError
        name, endpoint = "build-check", "jarvis-build"
    else:
        if os.environ.get("JARVIS_RESEARCH_NODE") != "1":
            raise ValueError
        name, endpoint = "research", _ALIAS
    folder = Path.home() / ".config" / "jarvis" / name
    info = folder.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
        or not re.fullmatch(r"/[A-Za-z0-9/._-]+", str(folder))
    ):
        raise ValueError
    config = folder / "node.json"
    key = folder / "id_ed25519"
    hosts = folder / "known_hosts"
    _private(config, 1024)
    _private(key, 16384)
    _private(hosts, 1024)
    data = json.loads(config.read_text("utf-8"), object_pairs_hook=_unique)
    if (
        type(data) is not dict
        or data.keys() != {"enabled", "user", "host"}
        or data["enabled"] is not True
        or data["user"] != endpoint
        or type(data["host"]) is not str
    ):
        raise ValueError
    host = ipaddress.IPv4Address(data["host"])
    if not any(host in network for network in _LAN):
        raise ValueError
    # A dedicated single pin. Reject patterns, includes, fallback hosts,
    # revocation markers, certificate authorities and key-type changes.
    alias, kind, encoded = hosts.read_text("ascii").split()
    pub = base64.b64decode(encoded, validate=True)
    if (
        alias != endpoint
        or kind != "ssh-ed25519"
        or len(pub) != 51
        or not pub.startswith(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20")
    ):
        raise ValueError
    return [
        "/usr/bin/ssh",
        "-F",
        "/dev/null",
        "-T",
        "-oBatchMode=yes",
        "-oConnectTimeout=2",
        "-oConnectionAttempts=1",
        "-oStrictHostKeyChecking=yes",
        "-oUpdateHostKeys=no",
        "-oGlobalKnownHostsFile=/dev/null",
        f"-oUserKnownHostsFile={hosts}",
        "-oHostKeyAlgorithms=ssh-ed25519",
        f"-oHostKeyAlias={endpoint}",
        "-oIdentitiesOnly=yes",
        "-oIdentityAgent=none",
        "-oPreferredAuthentications=publickey",
        "-oClearAllForwardings=yes",
        "-oForwardAgent=no",
        "-oForwardX11=no",
        "-i",
        str(key),
        f"{endpoint}@{host}",
    ]


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise ValueError("Search stopped.")


def _wire(request, cancel, timeout, *, build=False):
    """Bound both pipes and the entire SSH process, even on a stalled peer."""
    end = time.monotonic() + timeout
    handshake_end = min(end, time.monotonic() + 3)
    args = _command(build=True) if build else _command()
    payload = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    if len(payload) > (_MAX_BUILD_INPUT if build else _MAX_INPUT):
        raise ValueError
    _check(cancel)
    reply = bytearray()
    with subprocess.Popen(
        args,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    ) as child:
        try:
            with selectors.DefaultSelector() as poll:
                pending = memoryview(payload)
                ready = build  # Build checks use a different key, command and protocol.
                if ready:
                    poll.register(child.stdin, selectors.EVENT_WRITE)
                poll.register(child.stdout, selectors.EVENT_READ)
                while True:
                    _check(cancel)
                    remaining = (end if ready else handshake_end) - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    if not poll.get_map():
                        try:
                            if child.wait(timeout=min(0.1, remaining)) != 0:
                                raise ValueError
                            break
                        except subprocess.TimeoutExpired:
                            continue
                    for event, _ in poll.select(min(remaining, 0.1)):
                        if event.fileobj is child.stdin:
                            _check(cancel)
                            pending = pending[os.write(child.stdin.fileno(), pending[:4096]) :]
                            if not pending:
                                poll.unregister(child.stdin)
                                child.stdin.close()
                        else:
                            chunk = os.read(child.stdout.fileno(), 8192)
                            if not ready:
                                reply.extend(chunk)
                                if not chunk or not _READY.startswith(reply):
                                    raise ValueError
                                if reply == _READY:
                                    ready = True
                                    reply.clear()
                                    poll.register(child.stdin, selectors.EVENT_WRITE)
                                continue
                            if pending or len(reply) + len(chunk) > _MAX_REPLY:
                                raise ValueError
                            if chunk:
                                reply.extend(chunk)
                            else:
                                poll.unregister(child.stdout)
        finally:
            if child.poll() is None:
                child.kill()
    if not reply.endswith(b"\n") or reply.count(b"\n") != 1:
        raise ValueError
    return json.loads(reply.decode("utf-8"), object_pairs_hook=_unique)


def _request(payload, cancel, timeout):
    _check(cancel)
    try:
        msg = _wire(payload, cancel, timeout)
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        msg = None
    _check(cancel)
    if (
        type(msg) is not dict
        or type(msg.get("v")) is not int
        or msg["v"] != _CONTRACT["v"]
        or msg.get("provider") != _CONTRACT["provider"]
        or msg.get("ok") is not True
    ):
        return None
    if payload["op"] == "health":
        return msg.keys() == {"v", "provider", "ok"}
    if msg.keys() == {"v", "provider", "ok", "result"}:
        return msg["result"]
    return None


def health():
    return _request({**_CONTRACT, "op": "health"}, None, 3) is True


def _text(value, size):
    return (
        type(value) is str
        and 0 < len(value) <= size
        and value.isprintable()
        and value.strip()
        and "<" not in value
        and ">" not in value
    )


def _source(row, safe_url):
    return type(row) is dict and _text(row.get("title"), 240) and safe_url(row.get("url"))


def search(query, *, cancel, validate_query, safe_url, context):
    """Accept only public snippets the local quick search can serialize."""
    query = validate_query(query)
    rows = _request({**_CONTRACT, "op": "search", "query": query}, cancel, 7)
    if type(rows) is not list or not 1 <= len(rows) <= 12:
        return None
    seen = set()
    for row in rows:
        if (
            not _source(row, safe_url)
            or row.keys() != {"title", "url", "snippet"}
            or not _text(row["snippet"], 400)
        ):
            return None
        parts = urlsplit(row["url"])
        identity = parts.hostname, parts.path.rstrip("/"), parts.query
        if identity in seen:
            return None
        seen.add(identity)
    try:
        context(rows)
    except ValueError:
        return None
    _check(cancel)
    return rows


def research(query, *, budget, seconds, cancel, validate_query, safe_url, public_link, planner):
    """Rebuild source IDs, cross-checks, stats and the trusted header locally."""
    query = validate_query(query)
    if seconds is None:
        seconds = int(planner._WALL)
    if (
        type(budget) is not int
        or not 512 <= budget <= 36000
        or type(seconds) is not int
        or not 1 <= seconds <= 60
    ):
        raise ValueError("Invalid research budget.")
    packet = _request(
        {
            **_CONTRACT,
            "op": "research",
            "query": query,
            "budget": budget,
            "seconds": max(1, seconds - 1),
        },
        cancel,
        seconds,
    )
    if type(packet) is not dict or packet.keys() != {"queries", "rows"}:
        return None
    queries, rows = packet["queries"], packet["rows"]
    # At most one index query with 12 sources, plus 16 direct reads.
    if (
        type(queries) is not int
        or not 0 <= queries <= 1
        or type(rows) is not list
        or not 1 <= len(rows) <= 28
    ):
        return None
    # Source deduplication can ignore www., fragments and trailing slashes,
    # but those variants cannot impersonate a guest's explicit link.
    requested = {public_link(match[0]) for match in planner._URL.finditer(query)}
    direct = {planner._identity(url) for url in requested}
    if (
        direct
        and queries
        and not (planner._terms(planner._URL.sub(" ", query)) - planner._LINK_INSTRUCTIONS)
    ):
        return None
    seen, read = set(), set()
    for row in rows:
        if (
            not _source(row, safe_url)
            or row.keys() != {"title", "url", "read", "excerpt"}
            or type(row["read"]) is not bool
            or not _text(row["excerpt"], budget if row["read"] else 400)
        ):
            return None
        identity = planner._identity(row["url"])
        if identity in seen or (identity in direct and row["url"] not in requested):
            return None
        seen.add(identity)
        if row["read"]:
            read.add(identity)
    if (
        len(read) > 16
        or len(seen - direct) > 12 * queries
        or (direct and not direct.intersection(read))
        or (seen & direct) - read
        or len(planner._json(rows)) > budget
    ):
        return None
    try:
        result = planner._packet(rows, queries, budget)
    except ValueError:
        return None
    _check(cancel)
    return result
