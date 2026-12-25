"""User decisions for a bounded subset of workspace requests from untrusted workers.

The orchestrator calls collect only for explicitly enabled tasks. The full local
web session alone may call decide. No worker token or model output is a decision.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import secrets
import stat
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from .approvals import action_digest

_FIELDS = {
    "list_files": {"path", "max_entries", "recursive"},
    "read_file": {"path", "max_chars"},
    "write_file": {"path", "content", "overwrite"},
}
_EXAMPLES = {
    "list_files": {"path": "."},
    "read_file": {"path": "notes.txt"},
    "write_file": {"path": "new.txt", "content": "first line\nsecond line"},
}
_LIMIT = 32768
# Seven characters, each potentially encoded as a six-character JSON escape.
# Only used to quarantine embedded, truncated or otherwise invalid envelopes.
_KEY = re.compile(r'[{,]\s*("(?:[^"\\]|\\.){1,42}")(?=\s*(?::|$))')


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return dict(pairs)


def _tools(value):
    if type(value) is not list or not all(type(v) is str and v in _FIELDS for v in value):
        raise ValueError("Unknown delegated tools")
    return set(value)


def proposal_guide(names=None):
    """Render a worker's enabled proposal formats without sharing any laptop data."""
    examples = [
        json.dumps({"request": {"name": name, "arguments": args}}, separators=(",", ":"))
        for name, args in _EXAMPLES.items()
        if names is None or name in names
    ]
    if not examples:
        return "No workspace operations are available. Answer in text. Never claim an action ran."
    lines = [
        "Propose one workspace action as plain JSON or answer normally. "
        "Only the user can approve it. You cannot act or see results.",
        *examples,
        'Keep the outer {"request": ...} object. Its only key is "request". '
        'Nest "name" and "arguments" inside. Replace example values. '
        "Relative paths only. No hidden files, traversal, shell, overwrite, extra keys, "
        "code fences or claims of execution.",
    ]
    if names is None or "write_file" in names:
        lines.append("write_file requires a new file and full content up to 16384 UTF-8 bytes.")
    return "\n".join(lines)


def _permissions(home, agent):
    """Only a private file can narrow the hard-coded ceiling. Fail closed on errors."""
    try:
        fd = os.open(home / "agent-tools.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return set(_FIELDS)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
        ):
            raise ValueError("Expected private agent tool policy")
        raw = stream.read(16385)
    if len(raw) > 16384:
        raise ValueError("Oversized agent tool policy")
    data = json.loads(raw, object_pairs_hook=_unique)
    if type(data) is not dict or data.keys() - {"allowed", "agents"}:
        raise ValueError("Invalid agent tool policy")
    allowed = _tools(data.get("allowed", list(_FIELDS)))
    agents = data.get("agents", {})
    if type(agents) is not dict:
        raise ValueError("Expected per-agent tool lists")
    limits = {key: _tools(value) for key, value in agents.items()}
    return allowed & limits.get(agent, allowed)


def _valid(name, args):
    if type(name) is not str or name not in _FIELDS or type(args) is not dict:
        return False
    if args.keys() - _FIELDS[name]:
        return False
    path = args.get("path", "." if name == "list_files" else None)
    if (
        type(path) is not str
        or not path.isprintable()
        or not 0 < len(path) <= 512
        or "\\" in path
        or path.startswith("/")
        or str(Path(path)) != path
        or any(part.startswith(".") or part != part.strip() for part in Path(path).parts)
        or (path == "." and name != "list_files")
    ):
        return False
    if name == "list_files":
        limit = args.get("max_entries", 100)
        return args.get("recursive", False) is False and type(limit) is int and 1 <= limit <= 100
    if name == "read_file":
        limit = args.get("max_chars", 20000)
        return type(limit) is int and 1 <= limit <= 20000
    content = args.get("content")
    return (
        args.get("overwrite", False) is False
        and type(content) is str
        and "\x00" not in content
        and len(content.encode()) <= 16384
    )


def parse_proposal(answer):
    """Return (name, args) or None for prose. Reject malformed requests as unsafe replies."""
    if not isinstance(answer, str) or "{" not in answer:
        return None
    if len(answer) <= _LIMIT and answer.lstrip().startswith("{") and len(answer.encode()) <= _LIMIT:
        try:
            data = json.loads(answer, object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            pass
        else:
            if "request" in data:
                req = data["request"]
                if (
                    data.keys() != {"request"}
                    or type(req) is not dict
                    or req.keys() != {"name", "arguments"}
                    or not _valid(req["name"], req["arguments"])
                ):
                    raise ValueError("Invalid workspace proposal")
                name, args = req["name"], req["arguments"]
                action_digest(name, args)  # Reject unpaired Unicode surrogates.
                return name, args
    # Never recover a request from prose, arrays, code fences, or duplicate keys.
    # Keep those payloads out of the answer and the coordinator's prompt too.
    for match in _KEY.finditer(answer):
        try:
            key = json.loads(match[1])
        except ValueError:
            continue
        if key == "request":
            raise ValueError("Expected one standalone workspace proposal")
    return None


@dataclass
class _Request:
    agent: str
    name: str
    arguments: dict
    deadline: float
    id: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    status: str = "pending"
    result: dict | None = None

    def view(self):
        return dict(
            id=self.id,
            agent=self.agent,
            name=self.name,
            arguments=copy.deepcopy(self.arguments),
            status=self.status,
            result=copy.deepcopy(self.result),
            expires_in=max(0, math.ceil(self.deadline - time.monotonic()))
            if self.status == "pending"
            else 0,
        )


class Requests:
    def __init__(self, app):
        self._owner = app.agent
        self._jobs = {}
        self._discarded = deque(maxlen=64)
        self._lock = threading.Lock()

    def available(self, agent):
        """This hint is never a grant. Check current policy again on collection and approval."""
        try:
            permitted = _permissions(self._owner.settings.home, agent)
            return permitted.intersection(
                schema["function"]["name"] for schema in self._owner.tools.schemas
            )
        except (OSError, ValueError, RecursionError):
            return set()

    def _allowed(self, agent, name, args):
        settings, tools = self._owner.settings, self._owner.tools
        root = tools.workspace
        target = root / args.get("path", ".")
        # Protect application files even on a custom installation with overlapping paths.
        if any(
            area.is_relative_to(root) and target.is_relative_to(area)
            for area in (settings.home, settings.inbox, settings.database)
        ):
            return False
        return name in self.available(agent)

    def _audit(self, job, agent, status, req=None):
        record = {"job": job, "agent": agent, "status": status}
        if req:
            record.update(
                request=req.id, tool=req.name, digest=action_digest(req.name, req.arguments)
            )
        self._owner.database.log_tool(
            "agent_request",
            record,
            status in {"approved", "done", "error"},
            status == "done",
            status,
        )

    def collect(self, job_id, agent_id, answer: str) -> str | None:
        """Accept one standalone JSON object per agent. Never parse prose as instructions."""
        try:
            proposal = parse_proposal(answer)
        except ValueError:
            self._audit(job_id, agent_id, "invalid")
            return
        if proposal is None:
            return
        name, args = proposal
        with self._lock:
            if job_id in self._discarded:
                return
            if job_id not in self._jobs and len(self._jobs) >= 16:
                self._forget(next(iter(self._jobs)))
            entries = self._jobs.setdefault(job_id, {})
            if len(entries) >= 32 or any(r.agent == agent_id for r in entries.values()):
                return
            deadline = time.monotonic() + self._owner.settings.approval_timeout
            request = _Request(agent_id, name, args, deadline)
            if not self._allowed(agent_id, name, args):
                request.status = "blocked"
            self._audit(job_id, agent_id, request.status, request)
            entries[request.id] = request
            return request.status

    def _expire(self, job_id):
        for req in self._jobs.get(job_id, {}).values():
            if req.status == "pending" and time.monotonic() >= req.deadline:
                req.status = "expired"
                self._audit(job_id, req.agent, req.status, req)

    def list(self, job_id):
        with self._lock:
            self._expire(job_id)
            return [r.view() for r in self._jobs.get(job_id, {}).values()]

    def decide(self, job_id, request_id, approve: bool) -> dict:
        if type(approve) is not bool or type(job_id) is not str or type(request_id) is not str:
            raise ValueError("Invalid request decision")
        with self._lock:
            self._expire(job_id)
            req = self._jobs.get(job_id, {}).get(request_id)
            if not req or req.status != "pending":
                raise ValueError("Request expired, already handled or unavailable")
            if not approve:
                req.status = "denied"
            elif not self._allowed(req.agent, req.name, req.arguments):
                req.status = "blocked"
            else:
                # Consume the ticket and audit the exact approval before any operation.
                req.status = "approved"
                self._audit(job_id, req.agent, req.status, req)
                digest = action_digest(req.name, req.arguments)
                try:
                    output = self._owner.tools.execute(
                        req.name,
                        copy.deepcopy(req.arguments),
                        lambda name, args: action_digest(name, args) == digest,
                    )
                    req.result = json.loads(output)
                    req.status = "done" if req.result["ok"] else "error"
                except Exception:
                    # A write may already have succeeded before the executor's audit failed.
                    req.status = "error"
                    req.result = {"ok": False, "error": "Check the workspace before retrying."}
            self._audit(job_id, req.agent, req.status, req)
            return req.view()

    def _forget(self, job_id):
        self._discarded.append(job_id)
        for req in self._jobs.pop(job_id, {}).values():
            if req.status == "pending":
                self._audit(job_id, req.agent, "discarded", req)

    def discard(self, job_id) -> None:
        with self._lock:
            self._forget(job_id)
