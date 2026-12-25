"""Browser-initiated checks of one pinned workspace source. No model or script execution."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import build_shelf
from .approvals import action_digest
from .sandbox import CommandSandbox
from .workspace import Workspace

# Fixed paths avoid filename arguments, local module shadowing and sibling files.
_COMMANDS = {
    "Python": ("python3", "-I", "-S", "-m", "py_compile", "source.py"),
    "Rust": ("rustc", "main.rs"),
}
_LIMIT = 512 * 1024
_EXPIRED = "This check expired or was already used. Preview the check again."
_CHANGED = "The file changed. Refresh My builds before checking it."


@dataclass(frozen=True)
class Plan:
    key: str
    language: str
    entry: str
    sha256: str

    def details(self):
        return {
            "id": self.key,
            "language": self.language,
            "entry": self.entry,
            "sha256": self.sha256,
            "argv": list(_COMMANDS[self.language]),
        }

    @property
    def digest(self):
        return action_digest("build_compile", self.details())


def _capture(agent, key):
    if agent.tools.policy != "ask":
        raise PermissionError("Checks require permission to run sandbox commands.")
    with build_shelf._selected(agent, key) as (item, fd, metadata):
        language = item["language"]
        if language not in _COMMANDS:
            raise ValueError("Choose a Python script or standalone Rust program.")
        if _COMMANDS[language][0] not in agent.tools.ALLOWED_COMMANDS:
            raise ValueError(f"The {language} compiler is unavailable.")
        if metadata.st_size > _LIMIT:
            raise ValueError("Choose a source file up to 512 KiB.")
        data = os.pread(fd, metadata.st_size + 1, 0)
        path = item["entry"]
        if len(data) != metadata.st_size or build_shelf._key(path, os.fstat(fd)) != key:
            raise ValueError(_CHANGED)
        if b"\x00" in data:
            raise ValueError("Choose a plain text source file.")
        data.decode("utf-8")
        with agent.tools.files.opened(path) as live:
            if build_shelf._key(path, os.fstat(live)) != key:
                raise ValueError(_CHANGED)
        return Plan(key, language, path, hashlib.sha256(data).hexdigest()), data


def _compile(plan: Plan, data: bytes):
    argv = list(_COMMANDS[plan.language])
    with tempfile.TemporaryDirectory(prefix="jarvis-one-file-") as folder:
        root = Path(folder)
        (root / argv[-1]).write_bytes(data)
        return CommandSandbox(Workspace(root)).run(
            argv, expected_files={argv[-1]: plan.sha256}, output_limit=8000, timeout=30
        )


class BuildVerifier:
    """Keep bounded, single-use approvals and the last verdict per file in this session."""

    def __init__(self, agent):
        self.agent = agent
        self.lock = threading.Lock()
        self.running = threading.Lock()
        self.pending = {}
        self.recent = {}

    def annotate(self, items):
        """Show manual results only for the exact file version checked in this session."""
        with self.lock:
            for item in items:
                if item["id"] in self.recent:
                    item["manual_check"] = self.recent[item["id"]]

    def plan(self, key):
        plan, _ = _capture(self.agent, key)
        token = secrets.token_hex(24)
        seconds = min(self.agent.settings.approval_timeout, 120)
        with self.lock:
            now = time.monotonic()
            self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
            if len(self.pending) >= 16:
                self.pending.pop(next(iter(self.pending)))
            self.pending[token] = (now + seconds, plan)
            return dict(
                **plan.details(),
                token=token,
                digest=plan.digest,
                expires_in=seconds,
                previous=self.recent.get(key),
            )

    def check(self, token, digest, confirm):
        if confirm is not True or not all(type(v) is str for v in (token, digest)):
            raise ValueError("Confirm this exact check first.")
        with self.lock:
            pending = self.pending.pop(token, None)
        if not pending or pending[0] <= time.monotonic() or pending[1].digest != digest:
            raise ValueError(_EXPIRED)
        if not self.running.acquire(blocking=False):
            raise ValueError("Another file check is in progress. Try again after it finishes.")
        try:
            plan = pending[1]
            current, data = _capture(self.agent, plan.key)
            if plan != current:
                raise ValueError(_CHANGED)
            if time.monotonic() >= pending[0]:
                raise ValueError(_EXPIRED)
            audit = {"digest": digest, "language": plan.language}
            success = False
            reason = "Could not finish the check"
            try:
                result = _compile(plan, data)
                success = result["returncode"] == 0 and not result.get("stopped")
                try:
                    live, _ = _capture(self.agent, plan.key)
                    stale = live != plan
                except (ValueError, OSError):
                    stale = True
                if stale:
                    reason = "File changed during check"
                    success = False
                else:
                    reason = "Compile check passed" if success else "Compile check failed"
                output = re.sub(
                    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]",
                    lambda match: f"\\u{ord(match[0]):04x}",
                    result["output"][:8000],
                )
                if not stale:
                    with self.lock:
                        self.recent.pop(plan.key, None)
                        self.recent[plan.key] = success
                        if len(self.recent) > 100:
                            self.recent.pop(next(iter(self.recent)))
                return dict(
                    success=success,
                    stale=stale,
                    stopped=result.get("stopped"),
                    output=output,
                    returncode=result["returncode"],
                )
            except OSError as exc:
                raise ValueError("The local sandbox could not complete this check.") from exc
            finally:
                self.agent.database.log_tool("build_compile", audit, True, success, reason)
        finally:
            self.running.release()


def route(handler, method, path):
    if path not in {"/api/builds/check-plan", "/api/builds/check"}:
        return False
    if handler.agent_client:
        raise PermissionError("Open My builds in the local app.")
    if method != "POST":
        handler._json({"error": "Not found"}, 404)
        return True
    verifier = handler.server.app.build_verifier
    body = handler._body(maximum=512)
    fields = {"id"} if path.endswith("-plan") else {"token", "digest", "confirm"}
    handler._keys(body, fields, fields)
    if path.endswith("-plan"):
        handler._json(verifier.plan(body["id"]))
    else:
        handler._json(verifier.check(**body))
    return True
