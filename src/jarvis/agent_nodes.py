"""Discover explicitly enrolled, expiring workers without scanning the LAN."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import os
import re
import stat
import subprocess
import tempfile
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import compute_dedicated, compute_nodes
from .agent_requests import parse_proposal
from .reasoning import get_effort
from .streaming import Cancelled

MAX_WORKERS = 8
HEALTH_TTL = 8
MAX_RETRY_SECONDS = 60
LEGACY_DRAFT_TOKENS = 1536
CONTEXT_TOKENS = 8192
MAX_DRAFT_TOKENS = 8192
MIN_REASONING_REPLY = 128
REASONING_PROFILES = frozenset(
    (
        "nine",
        "qwen4-35-iq3",
        "qwen4-35-iq4-cpu",
        "horizon",
        "horizon-heretic",
        "horizon7-heretic",
        "gemma12-heretic",
        "cascade30-heretic",
    )
)
EXTENDED_CONTEXT = {
    "nine": (16384, 32768),
    "gemma12-heretic": (16384, 32768),
    "cascade30-heretic": (16384, 32768),
    "qwen4-35-iq3": (16384, 32768),
    "qwen4-35-iq4-cpu": (16384, 32768),
}
CONTEXT_RESERVE = 32
MAX_RESPONSE_CHARS = 65536
MAX_GENERATION_SECONDS = 1800
MAX_GUEST_MS = 4 * 60 * 60 * 1000
NAME = re.compile(r"[a-z][a-z0-9_-]{0,25}")
PROFILES = {
    "qwen4-35-iq4-cpu": "Qwen 4 35B A3B SC117 UD-IQ4_XS CPU",
    "cascade30-heretic": "Nemotron Cascade 3 30B A3B Heretic Q4_0_L CPU",
    "horizon7-heretic": "K2 Horizon 7B Heretic Q4_K_M CPU",
    "gemma12-heretic": "Gemma 4 12B Heretic Q4_K_M CPU",
    "horizon": "K2 Horizon 3.7B Q4_K_M CPU",
    "horizon-heretic": "K2 Horizon 3.7B Heretic Q4_K_M CPU",
    "qwen4-35-iq3": "Qwen 4 35B A3B GSQ-RCO IQ3_S",
    "nine": "Qwen3.5 9B Q4",
    "coder": "Qwen3-Coder 30B A3B",
    "worker2": "Qwen3-Coder 30B A3B CPU",
    "cpu": "Qwen3.5 9B Q4 CPU",
    "tiny2": "Qwen3.5 2B Heretic Q4_K_M CPU",
    "tiny4": "Qwen3.5 4B Heretic Q4_K_M CPU",
}
SUBNETS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
MINING_ONLY = "Mining only. Disable dedicated Compute mode first."


class MiningOnly(ValueError):
    """This PC is reserved for dedicated Compute, independent of its AI registration."""


def _require_agent(root, item):
    if compute_dedicated.reserved(root.parent, item["target"]):
        raise MiningOnly(MINING_ONLY)


class ResponseLimit(ValueError):
    """The model stopped at its limit. The peer is still reachable."""

    def __init__(self):
        super().__init__("Worker reached its response limit before finishing.")


class ContextLimit(ValueError):
    """The worker cannot reserve enough space to answer this prompt."""

    def __init__(self):
        super().__init__("Worker needs a shorter task to fit its context window.")


class WorkerTimeout(TimeoutError):
    """A negotiated worker deadline elapsed before any usable text arrived."""


def _context(profile, health):
    """Negotiate physical slot size separately from maximum reply length."""
    if "context_tokens" not in health:
        return CONTEXT_TOKENS
    size = health["context_tokens"]
    if (
        type(size) is not int
        or size not in EXTENDED_CONTEXT.get(profile, ())
        or type(health.get("draft_tokens")) is not int
        or health["draft_tokens"] != MAX_DRAFT_TOKENS
    ):
        raise ValueError("Unsupported worker context")
    return size


def _token_limit(value, requested, context=CONTEXT_TOKENS):
    """Verify the worker's allowance against the request and its context window."""
    limit = value.get("token_limit", requested)
    prompt_tokens = value.get("prompt_tokens")
    capacity = context - CONTEXT_RESERVE
    if (
        type(limit) is not int
        or not 1 <= limit <= min(requested, MAX_DRAFT_TOKENS, capacity - 1)
        or (requested > LEGACY_DRAFT_TOKENS and "token_limit" not in value)
        or (
            context != CONTEXT_TOKENS
            and (
                "token_limit" not in value
                or type(prompt_tokens) is not int
                or not 1 <= prompt_tokens <= capacity - limit
            )
        )
    ):
        raise ResponseLimit
    if limit < requested:
        # A long task can leave fewer tokens for generation. Accept a reduced
        # ceiling only when the reported prompt and answer fill the usable window.
        if limit < 512 or type(prompt_tokens) is not int or prompt_tokens + limit != capacity:
            raise ResponseLimit
    return limit


def _draft(value, limit, context=CONTEXT_TOKENS, *, timed_out=False):
    """An untrusted draft may be reviewed as text. Never admit tool requests."""
    text = value.get("draft")
    prompt_tokens = value.get("prompt_tokens")
    fields = {"error", "draft", "prompt_tokens", "token_limit"}
    if timed_out:
        if value.keys() != fields:
            raise ResponseLimit
    else:
        fields.update(("tokens", "tokens_per_second"))
        if type(value.get("tokens")) is not int or value["tokens"] != limit:
            raise ResponseLimit
    if (
        value.keys() - fields
        or (
            prompt_tokens is not None
            and (type(prompt_tokens) is not int or not 0 <= prompt_tokens < context - limit)
        )
        or not isinstance(text, str)
        or not text.strip()
        or len(text) > (MAX_RESPONSE_CHARS if limit > LEGACY_DRAFT_TOKENS else 16000)
        or "\x00" in text
        or re.search(r"</?(?:tool_call|think)\b", text, re.I)
    ):
        raise ResponseLimit
    try:
        text.encode()
        proposal = parse_proposal(text)
    except (ValueError, RecursionError):
        raise ResponseLimit from None
    if proposal is not None:
        raise ResponseLimit
    return text


def valid_name(name):
    return (
        isinstance(name, str)
        and NAME.fullmatch(name)
        and name not in ("iphone", "local", "laptop", "auto", "synthesis")
    )


def check_target(target):
    if not isinstance(target, str) or not re.fullmatch(
        r"[a-z_][a-z0-9_-]{0,31}@[0-9.]{7,15}", target
    ):
        raise ValueError("Use a trusted user and private IPv4 address")
    host = ipaddress.IPv4Address(target.split("@")[1])
    if not any(host in net for net in SUBNETS):
        raise ValueError("Agents must be on your private network")
    return target


def private(path, folder=False):
    info = path.lstat()
    expected = stat.S_ISDIR if folder else stat.S_ISREG
    if (
        not expected(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or (not folder and (info.st_nlink != 1 or info.st_size > 8192))
    ):
        raise ValueError("Check private agent file permissions")
    # A re-enrollment or key rotation must invalidate even an identical JSON profile.
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size


def revision(name, stamp):
    """Opaque version of both the registration and its authentication key."""
    return hashlib.sha256(repr((name, stamp)).encode()).hexdigest()


def _stamp(root, name):
    if not valid_name(name):
        raise ValueError("Unknown agent")
    private(root, True)
    return private(root / (name + ".json")), private(root / (name + ".key"))


def load(root, name, *, with_stamp=False):
    stamp = _stamp(root, name)
    item = json.loads((root / (name + ".json")).read_text())
    required = {"id", "target", "label", "expires", "enabled", "profile"}
    if (
        not isinstance(item, dict)
        or set(item) not in (required, required | {"host_key", "quick_key"})
        or item["id"] != name
        or type(item["expires"]) is not int
        or not 0 < item["expires"] < 4102444800
        or type(item["enabled"]) is not bool
        or item["profile"] not in PROFILES
        or not isinstance(item["label"], str)
        or not 1 <= len(item["label"]) <= 80
        or not item["label"].isprintable()
    ):
        raise ValueError("Invalid agent registration")
    check_target(item["target"])
    if "host_key" in item:
        from .quick_pc import fingerprint

        fingerprint(item["host_key"])
        if type(item["quick_key"]) is not str or not re.fullmatch(
            "[a-f0-9]{64}", item["quick_key"]
        ):
            raise ValueError("Invalid AI helper key binding")
    return (item, stamp) if with_stamp else item


def save(root, item):
    private(root, True)
    if not valid_name(item.get("id")):
        raise ValueError("Invalid agent name")
    if item.get("enabled"):
        _require_agent(root, item)
    with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as out:
        json.dump(item, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, root / (item["id"] + ".json"))


@contextmanager
def _destination(root, item):
    destination = compute_nodes.ssh_target(root.parent, item["target"])
    if "host_key" not in item:
        yield destination
        return
    # Store the pin inside the revision-bound registration. A per-request
    # known_hosts file lets OpenSSH verify this exact key without changing
    # or trusting any user's general SSH configuration.
    from .quick_pc import _private_file, _save, fingerprint, pin_options

    key = item["host_key"]
    expected = fingerprint(key)
    client = root / (item["id"] + ".key")
    if hashlib.sha256(_private_file(client)).hexdigest() != item["quick_key"]:
        raise ValueError("This helper key has changed")
    address = item["target"].split("@")[1]
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="jarvis-host-") as folder:
        hosts = Path(folder) / "known_hosts"
        _save(hosts, f"{address} {key}\n".encode("ascii"))
        # If the forced bridge is missing, fail instead of passing JSON to a shell.
        yield [*pin_options(hosts, item["target"], expected=expected), *destination, "false"]


def exchange(root, item, request, cancel, timeout):
    if not item["enabled"] or item["expires"] <= time.time():
        raise ValueError("Worker disabled or expired")
    if cancel.is_set():
        raise Cancelled("Agent task stopped")
    # Check at dispatch, never inside the response polling loop.
    _require_agent(root, item)
    raw = json.dumps(request, ensure_ascii=False).encode()
    if len(raw) > 100000:
        raise ValueError("Task too large")
    # JSON may escape each character with six bytes. Retain the original
    # transport limit for health probes, legacy workers and short answers.
    max_reply = 100000
    if request.get("limit", 0) > LEGACY_DRAFT_TOKENS:
        max_reply = 6 * MAX_RESPONSE_CHARS + 4096
    args = [
        "/usr/bin/ssh",
        "-F",
        "/dev/null",
        "-T",
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oUpdateHostKeys=no",
        "-oConnectTimeout=4",
        "-oIdentitiesOnly=yes",
        "-oIdentityAgent=none",
        "-oClearAllForwardings=yes",
        "-oForwardAgent=no",
        "-oServerAliveInterval=10",
        "-oServerAliveCountMax=2",
        "-i",
        str(root / (item["id"] + ".key")),
    ]
    # Cap untrusted replies before allocating memory. The key enforces a fixed bridge command.
    with (
        _destination(root, item) as destination,
        subprocess.Popen(
            [*args, *destination],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        ) as proc,
    ):
        import selectors

        response = bytearray()
        remaining = memoryview(raw)
        end = time.monotonic() + timeout
        try:
            with selectors.DefaultSelector() as poll:
                poll.register(proc.stdin, selectors.EVENT_WRITE)
                poll.register(proc.stdout, selectors.EVENT_READ)
                eof = False
                while not eof:
                    if cancel.is_set():
                        raise Cancelled("Agent task stopped")
                    if time.monotonic() > end or time.time() >= item["expires"]:
                        raise ValueError("Worker timed out or expired")
                    for event, _ in poll.select(0.15):
                        if event.fileobj == proc.stdin:
                            remaining = remaining[os.write(proc.stdin.fileno(), remaining[:4096]) :]
                            if not remaining:
                                poll.unregister(proc.stdin)
                                proc.stdin.close()
                        else:
                            chunk = os.read(proc.stdout.fileno(), 8192)
                            if not chunk:
                                eof = True
                                break
                            response.extend(chunk)
                            if len(response) > max_reply:
                                raise ValueError("Worker response too large")
            if proc.wait(timeout=2) != 0:
                raise ValueError("SSH connection failed")
        finally:
            if proc.poll() is None:
                proc.kill()
        value = json.loads(response)
        if not isinstance(value, dict) or (
            value.get("error")
            and not (
                request["type"] == "ask"
                and (
                    value["error"] in ("response_limit", "context_limit")
                    or ("guest_ms" in request and value["error"] == "time_limit")
                )
            )
        ):
            raise ValueError("Worker unavailable or response incomplete")
        return value, len(raw), len(response)


class Registry:
    def __init__(self, settings):
        self.root = settings.home / "agents.d"
        self.lock = threading.Lock()
        self.cache = {}
        self.pending = {}
        self.invalidated = set()

    def _read(self, name, *, with_stamp=False):
        try:
            return load(self.root, name, with_stamp=with_stamp)
        except (ValueError, TypeError, RecursionError, OSError, KeyError):
            raise ValueError("Unknown or invalid agent registration") from None

    def _snapshots(self):
        if not self.root.is_dir():
            return []
        rows = []
        for path in sorted(self.root.glob("*.json")):
            try:
                rows.append(self._read(path.stem, with_stamp=True))
            except ValueError:
                continue
            if len(rows) >= MAX_WORKERS:
                break
        return rows

    def registrations(self):
        return [item for item, _ in self._snapshots()]

    def configure(self, name, enabled):
        if type(enabled) is not bool:
            raise ValueError("Use a boolean for enabled")
        with self.lock:
            item = self._read(name)
            if enabled and item["expires"] <= time.time():
                raise ValueError("This registration has expired")
            save(self.root, dict(item, enabled=enabled))
            self.cache.pop(name, None)

    @staticmethod
    def _row(item):
        name = item["id"]
        expired = item["expires"] <= time.time()
        row = dict(
            id=name,
            label=item["label"],
            kind="ssh",
            model=PROFILES[item["profile"]],
            capabilities=[],
            online=False,
            enabled=item["enabled"] and not expired,
            busy=False,
            expires_at=datetime.fromtimestamp(item["expires"], timezone.utc).isoformat(),
            reason="",
        )
        if not row["enabled"]:
            return dict(row, reason="Expired" if expired else "Paused")
        return row

    def _current(self, item, stamp):
        try:
            return item["expires"] > time.time() and _stamp(self.root, item["id"]) == stamp
        except (OSError, ValueError):
            return False

    def _health(self, item):
        # The Computers screen can explicitly test a paused PC without scheduling it.
        _require_agent(self.root, item)
        row = self._row(item)
        try:
            result, _, _ = exchange(self.root, item, {"type": "health"}, threading.Event(), 6)
            _require_agent(self.root, item)
            caps = result["capabilities"]
            if (
                type(result["version"]) is not int
                or result["version"] != 1
                or type(result["expires"]) is not int
                or result["profile"] != item["profile"]
                or result["model"] != row["model"]
                or result["expires"] != item["expires"]
                or type(caps) is not list
                or not 0 < len(caps) <= 5
                or any(
                    c not in ("coding", "review", "reasoning", "summarize", "text") for c in caps
                )
            ):
                raise ValueError
            context = _context(item["profile"], result)
            row.update(online=True, capabilities=caps)
            # Older bridges omit this field. Only negotiate the known upgrade.
            if (
                type(result.get("draft_tokens")) is int
                and result["draft_tokens"] == MAX_DRAFT_TOKENS
            ):
                row["draft_tokens"] = MAX_DRAFT_TOKENS
                if result.get("guest_deadline") is True:
                    row["guest_deadline"] = True
                # A general "reasoning" skill does not imply wire protocol
                # support. Older bridges reject unknown request fields.
                if (
                    item["profile"] in REASONING_PROFILES
                    and result.get("reasoning_control") is True
                ):
                    row["reasoning_control"] = True
            if context != CONTEXT_TOKENS:
                row["context_tokens"] = context
        except MiningOnly:
            raise
        except (
            ValueError,
            OSError,
            TypeError,
            KeyError,
            RecursionError,
            subprocess.SubprocessError,
        ):
            row["reason"] = "Waiting for the registered worker. Reconnect checks are automatic."
        return row

    def _refresh(self, item, stamp):
        name = item["id"]
        try:
            if not self._current(item, stamp):
                return self._changed(item)
            try:
                row = self._health(item)
            except MiningOnly:
                return self._reserved_row(item)
            with self.lock:
                if (name, stamp) in self.invalidated or not self._current(item, stamp):
                    return self._changed(item)
                if name not in self.cache and len(self.cache) >= MAX_WORKERS:
                    self.cache.pop(next(iter(self.cache)))
                previous = self.cache.get(name)
                same = previous is not None and previous[0] == stamp
                if row["online"]:
                    row["last_success"] = datetime.now(timezone.utc).isoformat()
                else:
                    # Never carry history across a key or registration change.
                    prior = previous[2] if same else {}
                    row["last_success"] = prior.get("last_success")
                    row["retry_seconds"] = min(
                        MAX_RETRY_SECONDS, max(HEALTH_TTL, 2 * prior.get("retry_seconds", 0))
                    )
                self.cache[name] = (stamp, time.monotonic(), row)
            return row
        finally:
            with self.lock:
                self.pending.pop((name, stamp), None)
                self.invalidated.discard((name, stamp))

    def _schedule(self, submit, item, stamp, fresh):
        # A reservation can change without rotating the key or invalidating the AI stamp.
        if reserved := self._reservation(item):
            return reserved
        if not item["enabled"] or item["expires"] <= time.time():
            return self._row(item)
        name = item["id"]
        key = name, stamp
        with self.lock:
            # Share one live check across the browser, CLI and task preflight.
            if key in self.pending:
                return self.pending[key]
            cached = self.cache.get(name)
            if (
                not fresh
                and cached
                and cached[0] == stamp
                and time.monotonic() - cached[1] < cached[2].get("retry_seconds", HEALTH_TTL)
            ):
                return cached[2]
            if len(self.pending) >= MAX_WORKERS:
                return dict(
                    self._row(item), reason="Checking other registrations. Refresh shortly."
                )
            future = submit(self._refresh, item, stamp)
            self.pending[key] = future
            return future

    @staticmethod
    def _changed(item):
        row = Registry._row(item)
        return dict(
            row, enabled=False, reason=row["reason"] or "Registration changed. Refresh devices."
        )

    def _invalidate_health(self, name):
        # A role can be released while an earlier probe is still on the wire.
        # Keep its slot occupied, but never publish or cache that probe.
        with self.lock:
            self.cache.pop(name, None)
            self.invalidated.update(key for key in self.pending if key[0] == name)

    def _reservation(self, item):
        if compute_dedicated.reserved(self.root.parent, item["target"]):
            return self._reserved_row(item)
        return None

    def _reserved_row(self, item):
        self._invalidate_health(item["id"])
        row = self._row(item)
        row.update(enabled=False, dedicated=True, saved_enabled=item["enabled"])
        if row["reason"] != "Expired":
            row["reason"] = MINING_ONLY
        # The role may have changed between checks. Missing presentation
        # metadata must never turn a refused request back into a live probe.
        compute_id = compute_dedicated.reservation_id(self.root.parent, item["target"])
        if compute_id:
            row["compute_id"] = compute_id
        return row

    def _rows(self, snapshots, fresh=False, *, cancel=None):
        if not snapshots:
            return []
        # Cache hits and callers sharing an existing probe need no executor.
        pool = None

        def submit(*args):
            nonlocal pool
            if pool is None:
                pool = ThreadPoolExecutor(max_workers=MAX_WORKERS)
            return pool.submit(*args)

        try:
            checks = [self._schedule(submit, item, stamp, fresh) for item, stamp in snapshots]
            live = [check for check in checks if isinstance(check, Future)]
            if live and cancel is None:
                wait(live)
            elif live:
                # During a long plan the preflight may expire. A stopped task
                # must not lose the final review window waiting for fresh health.
                pending = live
                while pending and not cancel.is_set():
                    _, pending = wait(pending, timeout=0.1)
        finally:
            # A bounded probe is shared with other callers. Let it finish even
            # when the task that launched it has stopped waiting.
            if pool is not None:
                pool.shutdown(wait=False)
        if cancel is not None and cancel.is_set():
            raise Cancelled("Agent task stopped")
        rows = []
        for (item, stamp), check in zip(snapshots, checks, strict=True):
            row = check.result() if isinstance(check, Future) else check
            # A slower peer may have held up this entire response. Do not publish
            # a previously ready agent after its permission or lease has changed.
            if (
                live
                and row["enabled"]
                and compute_dedicated.reserved(self.root.parent, item["target"])
            ):
                row = self._reserved_row(item)
            elif row["enabled"] and not self._current(item, stamp):
                row = self._changed(item)
            rows.append(
                dict(
                    row,
                    capabilities=list(row["capabilities"]),
                    revision=revision(item["id"], stamp),
                )
            )
        return rows

    def probe(self, item, fresh=False):
        current, stamp = self._read(item["id"], with_stamp=True)
        if current != item:
            return self._changed(item)
        row = self._rows([(current, stamp)], fresh=fresh)[0]
        if row["reason"] == MINING_ONLY:
            raise MiningOnly(MINING_ONLY)
        return row

    def describe(self, names=None):
        """Probe only selected IDs, within the same capped roster shown in the UI."""
        snapshots = self._snapshots()
        if names is not None:
            selected = set(names)
            snapshots = [pair for pair in snapshots if pair[0]["id"] in selected]
        rows = self._rows(snapshots)
        if names is not None and any(row["reason"] == MINING_ONLY for row in rows):
            raise MiningOnly(MINING_ONLY)
        return rows

    def ask(
        self,
        name,
        prompt,
        cancel,
        limit=1024,
        *,
        expected_revision=None,
        allow_partial=False,
        deadline=None,
    ):
        if type(allow_partial) is not bool:
            raise ValueError("Choose whether to allow a partial draft.")
        if deadline is not None and (
            not allow_partial or type(deadline) not in (int, float) or not math.isfinite(deadline)
        ):
            raise ValueError("A guest deadline requires text-only partial replies.")
        if cancel.is_set():
            raise Cancelled("Agent task stopped")
        item, stamp = self._read(name, with_stamp=True)
        if expected_revision is not None and revision(name, stamp) != expected_revision:
            raise ValueError("Worker registration changed")
        row = self._rows([(item, stamp)], cancel=cancel)[0]
        if not row["online"]:
            if row.get("reason") == MINING_ONLY:
                raise MiningOnly(MINING_ONLY)
            raise ValueError("Worker unavailable")
        context = _context(item["profile"], row)
        if type(limit) is not int or not 1 <= limit <= min(
            MAX_DRAFT_TOKENS, row.get("draft_tokens", LEGACY_DRAFT_TOKENS)
        ):
            raise ValueError("Unsupported worker token limit.")
        if self._read(name, with_stamp=True) != (item, stamp) or item["expires"] <= time.time():
            raise ValueError("Worker unavailable")
        try:
            timeout = MAX_GENERATION_SECONDS + 20 if limit > LEGACY_DRAFT_TOKENS else 440
            request = dict(type="ask", prompt=prompt, limit=limit)
            if context != CONTEXT_TOKENS:
                request["context_tokens"] = context
            if row.get("reasoning_control") is True and limit >= MIN_REASONING_REPLY:
                # Keep the owner's choice local to the hub and read it for each
                # new task, even when reusing a cached health check.
                request["reasoning_effort"] = get_effort(self.root.parent)
            if deadline is not None and row.get("guest_deadline") is True:
                # Do not send a clock reading across machines. Reserve time for
                # the SSH handshake and for returning the bounded JSON response.
                sent = time.monotonic()
                remaining = deadline - sent
                if remaining <= 0:
                    raise WorkerTimeout
                duration = min(MAX_GUEST_MS, int((remaining - min(5, remaining * 0.15)) * 1000))
                if duration < 1:
                    raise WorkerTimeout
                request["guest_ms"] = duration
                timeout = min(remaining, duration / 1000 + 20)
            value, tx, rx = exchange(self.root, item, request, cancel, timeout)
            _require_agent(self.root, item)
            if deadline is not None:
                if cancel.is_set():
                    raise Cancelled("Agent task stopped")
                if time.monotonic() >= deadline:
                    raise WorkerTimeout
            # Do not let a stale worker or a response field increase the
            # negotiated window. Keep the original draft schema unchanged.
            if context != CONTEXT_TOKENS:
                if (
                    type(value.get("context_tokens")) is not int
                    or value["context_tokens"] != context
                ):
                    raise ValueError
                value = dict(value)
                del value["context_tokens"]
            elif "context_tokens" in value:
                raise ValueError
            if value.get("error") == "context_limit":
                raise ContextLimit
            timed_out = value.get("error") == "time_limit"
            if timed_out and (
                "guest_ms" not in request or time.monotonic() < sent + request["guest_ms"] / 1000
            ):
                raise ValueError
            partial = timed_out or value.get("error") == "response_limit"
            limit = _token_limit(value, limit, context)
            if partial:
                if not allow_partial:
                    raise ResponseLimit
                if timed_out and not value.get("draft"):
                    raise WorkerTimeout
                text = _draft(value, limit, context, timed_out=timed_out)
            else:
                if value.get("error") or "draft" in value or "partial" in value:
                    raise ValueError
                text = value["answer"]
                max_chars = MAX_RESPONSE_CHARS if limit > LEGACY_DRAFT_TOKENS else 16000
                if not isinstance(text, str) or not text.strip() or len(text) > max_chars:
                    raise ValueError
                text.encode()
            speed = value.get("tokens_per_second")
            if (
                type(speed) not in (int, float)
                or not 0 < speed < 100000
                or not math.isfinite(speed)
            ):
                speed = None
            result = dict(answer=text, tokens_per_second=speed, request_bytes=tx, response_bytes=rx)
            if "token_limit" in value:
                result["token_limit"] = limit
            if partial:
                result["partial"] = True
                if timed_out:
                    result["limit_reason"] = "time"
            for source, field, cap in (
                ("tokens", "generated_tokens", limit),
                ("prompt_tokens", "prompt_tokens", context),
            ):
                count = value.get(source)
                if type(count) is int and 0 < count <= cap:
                    result[field] = count
            return result
        except MiningOnly:
            self._invalidate_health(name)
            raise
        except (Cancelled, ResponseLimit, ContextLimit, WorkerTimeout):
            raise
        except (
            ValueError,
            OSError,
            TypeError,
            KeyError,
            RecursionError,
            subprocess.SubprocessError,
        ):
            with self.lock:
                self.cache.pop(name, None)
            raise ValueError("Worker disconnected or did not finish its answer") from None
