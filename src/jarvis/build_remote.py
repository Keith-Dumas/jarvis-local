"""Owner-only Python checks. Only an approved, unchanged snapshot leaves this PC."""

import hashlib
import importlib.util
import json
import os
import re
import secrets
import stat
import threading
import time
from functools import lru_cache
from pathlib import Path

from . import build_shelf, task_notebook

_EXPIRED = "This approval expired or was already used. Preview the selected files again."
_PAUSED = "Resume remote access and Compute before checking projects."
_LIMIT = 128


def _client_path():
    # Use the same checked helper directory in source and wheel installs.
    from .quick_pc import asset_path

    asset_path("build_check/worker.py")
    return asset_path("build_check/client.py")


def enabled():
    if os.environ.get("JARVIS_BUILD_CHECK") != "1":
        return False
    try:
        _client_path()
    except ValueError:
        return False
    return True


@lru_cache(maxsize=1)
def _client():
    spec = importlib.util.spec_from_file_location("_owner_build_check", _client_path())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Lease:
    """Stop or pause permanently invalidates previews and in-flight requests."""

    def __init__(self, monitor):
        self.monitor = monitor
        self.generation = monitor.stop_generation
        self.access = monitor.team.remote_access()

    def is_set(self):
        m = self.monitor
        return (
            self.access.is_set()
            or m.closed.is_set()
            or m.stop_generation != self.generation
            or m._stopped()
            or not enabled()
        )

    def check(self):
        if self.is_set():
            raise PermissionError(_PAUSED)


def _workspace(agent):
    files = agent.tools.files
    settings = agent.settings
    root = files.root
    home = Path.home()
    try:
        info = root.lstat()
        if (
            root != settings.workspace
            or root.resolve(strict=True) != root
            or not root.is_dir()
            or root in (Path("/"), home, settings.home)
            or home.is_relative_to(root)
            or root.is_relative_to(settings.inbox)
            or (root.is_relative_to(settings.home) and root != settings.home / "workspace")
            or any(root.is_relative_to(home / d) for d in (".ssh", ".config", ".gnupg"))
        ):
            raise PermissionError
    except (OSError, RuntimeError):
        raise PermissionError(
            "Choose a workspace separate from private folders and Inbox."
        ) from None
    return files, (root, info.st_dev, info.st_ino)


class _Project:
    """Keep descriptor access rooted at Workspace even for nested selections."""

    def __init__(self, files, root):
        self.files = files
        self.root = root

    def opened(self, name):
        return self.files.opened(str(self.root / name))


def _inspect(app, files, paths, mode):
    # Never read a protected tree even if a client submits a hand-written path.
    if type(paths) is not list or not 1 <= len(paths) <= _client().protocol.MAX_FILES:
        raise ValueError("Choose between 1 and 64 Python files.")
    settings = app.agent.settings
    for name in paths:
        _client().protocol.validate_path(name)
        if any(
            protected.is_relative_to(files.root) and (files.root / name).is_relative_to(protected)
            for protected in (settings.home, settings.database, settings.inbox)
        ):
            raise PermissionError("Choose only project files outside JARVIS data and Inbox.")
    # Present paths relative to the workspace. Inside the sandbox, remove
    # their common project folder so a sibling module remains importable.
    root = Path(os.path.commonpath([str(Path(path).parent) for path in paths]))
    while root.name.lower() in ("tests", "test", "src", "lib"):
        root = root.parent
    project = _Project(files, root)
    relative = [str(Path(path).relative_to(root)) for path in paths]
    manifest, data = _client()._selection(project, relative, mode)
    try:
        task_notebook._check_secrets(app, data["files"])
        task_notebook._check_secrets(app, dict(enumerate(paths)))
    except ValueError:
        raise ValueError("Remove credentials before checking these files.") from None
    remote_digest = manifest.pop("digest")
    manifest["root"] = str(root)
    for row in manifest["files"]:
        row["path"] = str(root / row["path"])
    manifest["digest"] = hashlib.sha256(
        json.dumps(manifest, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()
    return manifest, project, relative, remote_digest


def _list(app, lease):
    files, _ = _workspace(app.agent)
    settings = app.agent.settings
    protocol = _client().protocol

    def allowed(path):
        try:
            protocol.validate_path(str(path if path.suffix == ".py" else path / "sample.py"))
            return True
        except ValueError:
            return False

    items, _, truncated = build_shelf._scan(
        files,
        {settings.home, settings.database, settings.inbox},
        include=allowed,
        check=lease.check,
        suffix=".py",
    )
    # Manual discovery is metadata only. Read contents solely on a selected
    # preview and when verifying an approved set immediately before transfer.
    found = []
    for _, path, language in items:
        if language != "Python":
            continue
        if len(found) >= _LIMIT:
            truncated = True
            break
        lease.check()
        try:
            protocol.validate_path(path)
            task_notebook._check_secrets(app, {"name": path})
            with files.opened(path, os.O_PATH) as fd:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size > protocol.FILE_LIMIT:
                    continue
        except (ValueError, OSError):
            continue
        found.append(path)
    lease.check()
    return {"files": sorted(found), "truncated": truncated, "workspace": str(files.root)}


class Checks:
    def __init__(self, monitor, app):
        self.monitor = monitor
        self.app = app
        self.pending = {}
        self.lock = threading.Lock()
        self.running = threading.Lock()

    def blocked(self):
        monitor = self.monitor
        return bool(
            monitor.closed.is_set()
            or monitor._stopped()
            or not monitor.team
            or monitor.team.remote_paused
            or self.app.agent.tools.policy != "ask"
        )

    def _preview(self, paths, mode, lease):
        files, identity = _workspace(self.app.agent)
        manifest, *_ = _inspect(self.app, files, paths, mode)
        ticket = secrets.token_hex(24)
        with self.lock:
            lease.check()
            now = time.monotonic()
            self.pending = {
                k: p for k, p in self.pending.items() if p[0] > now and not p[1].is_set()
            }
            if len(self.pending) >= 12:
                self.pending.pop(next(iter(self.pending)))
            expires = now + min(120, self.app.agent.settings.approval_timeout)
            self.pending[ticket] = (expires, lease, identity, list(paths), mode, manifest["digest"])
        return {**manifest, "ticket": ticket}

    def _run(self, ticket, confirmed):
        if (
            confirmed is not True
            or type(ticket) is not str
            or not re.fullmatch("[0-9a-f]{48}", ticket)
        ):
            raise ValueError("Confirm the preview before sending these files.")
        with self.lock:
            pending = self.pending.pop(ticket, None)
        if not pending:
            raise ValueError(_EXPIRED)
        expires, lease, identity, paths, mode, digest = pending
        if time.monotonic() >= expires or lease.is_set():
            raise ValueError(_EXPIRED)
        if not self.running.acquire(blocking=False):
            raise ValueError("A project check is already running. Preview again when it finishes.")
        try:
            files, current = _workspace(self.app.agent)
            if current != identity:
                raise ValueError("The workspace changed. Preview the selected files again.")
            manifest, project, relative, remote_digest = _inspect(self.app, files, paths, mode)
            if manifest["digest"] != digest:
                raise ValueError("The project changed. Preview the selected files again.")
            if time.monotonic() >= expires:
                raise ValueError(_EXPIRED)
            lease.check()
            reason = "Remote check did not complete"
            success = False
            try:
                result = _client().run(project, relative, mode, remote_digest, cancel=lease)
                lease.check()
                # A slow worker may have checked an earlier revision. Never show its
                # verdict as current after a local edit, deletion or workspace swap.
                reason = "Project changed during check"
                try:
                    live, current = _workspace(self.app.agent)
                    if current != identity:
                        raise ValueError
                    latest, *_ = _inspect(self.app, live, paths, mode)
                    if latest["digest"] != digest:
                        raise ValueError
                except (OSError, ValueError):
                    raise ValueError(
                        "The project changed during the check. Preview the files and run again."
                    ) from None
                lease.check()
                reason = result["status"]
                success = reason == "passed"
                return result
            finally:
                # The receipt excludes source, output, ticket and file names.
                self.app.agent.database.log_tool(
                    "build_remote",
                    {"mode": mode, "files": len(paths), "digest": digest},
                    True,
                    success,
                    reason,
                )
        finally:
            self.running.release()

    def handle(self, body):
        if not enabled():
            raise PermissionError("The optional build PC is disabled.")
        if self.app.agent.tools.policy != "ask":
            raise PermissionError("Project checks require permission to run sandbox commands.")
        if self.blocked():
            raise PermissionError(_PAUSED)
        lease = _Lease(self.monitor)
        lease.check()
        if body == {"action": "list"}:
            return _list(self.app, lease)
        if body == {"action": "check"}:
            online = _client().health(cancel=lease)
            lease.check()
            return {"online": online}
        if body.get("action") == "preview" and body.keys() == {"action", "paths", "mode"}:
            return self._preview(body["paths"], body["mode"], lease)
        if body.get("action") == "run" and body.keys() == {"action", "ticket", "confirmed"}:
            return self._run(body["ticket"], body["confirmed"])
        raise ValueError("Choose a project check action and only its required fields.")
