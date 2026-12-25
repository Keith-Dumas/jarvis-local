"""Operator-approved document checks. Never dispatch tasks from the inbox or chat."""

import hashlib
import os
import secrets
import stat
import threading
import time
from pathlib import Path

from . import compute_dedicated, compute_nodes, document_audit, utility_runner

TTL = 120
KINDS = {".txt": "text", ".md": "text", ".csv": "text", ".jsonl": "jsonl"}
INVALID = (OSError, ValueError, TypeError, KeyError, RecursionError)
STALE = "The file or destination changed. Preview it again."
LOCAL = dict(id="local", label="Laptop", state="ready")


def _read(files, path):
    if (
        type(path) is not str
        or not 0 < len(path) <= 1024
        or not path.isprintable()
        or path != path.strip()
        or any(not part or part.startswith(".") for part in path.split("/"))
        or Path(path).suffix.lower() not in KINDS
    ):
        raise ValueError("Choose a relative .txt, .md, .csv or .jsonl file in the workspace.")
    try:
        with files.opened(path, os.O_RDONLY | os.O_NOCTTY) as fd:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > document_audit.MAX_BYTES:
                raise ValueError("Choose a regular workspace file up to 16 MiB.")
            with os.fdopen(os.dup(fd), "rb") as stream:
                data = stream.read(info.st_size + 1)
            if len(data) != info.st_size:
                raise ValueError(STALE)
            with files.opened(path, os.O_RDONLY | os.O_NOCTTY) as second:
                after = os.fstat(second)
                if not os.path.samestat(info, after) or info.st_ctime_ns != after.st_ctime_ns:
                    raise ValueError(STALE)
    except OSError:
        raise ValueError("Choose a readable workspace file without links.") from None
    return data, hashlib.sha256(data).hexdigest()


class _Cancelled(Exception):
    pass


class Checks:
    """One expiring, single-use preview and one bounded job per laptop."""

    def __init__(self, app):
        self.app = app
        self.root = Path(app.agent.settings.home) / "utilities"
        self.lock = threading.Lock()
        self.ticket = self.job = self.worker = None
        self.cancel = threading.Event()
        self.started = 0.0
        self.closed = False

    def _route(self, item):
        """Check local permissions and resolve the pinned account without contacting it."""
        app = self.app
        if (
            app.compute._stopped()
            or app.compute.closed.is_set()
            or app.team.remote_paused
            or app.team.closed
            or app.defense.isolated_here
            or app.agent.tools.policy == "read-only"
            or compute_dedicated.reserved(app.agent.settings.home, item["target"])
        ):
            return None
        try:
            return utility_runner.route_digest(
                compute_nodes.ssh_target(self.root.parent, item["target"])
            )
        except INVALID:
            return None

    def _registration(self, device):
        return compute_nodes.read_registration(self.root, device, (["document-audit"],))

    def _devices(self):
        # Local files only. Opening the panel never connects to a PC.
        rows = [LOCAL.copy()]
        try:
            compute_nodes.private(self.root, True)
            compute_nodes.private(self.root / "devices", True)
            folders = sorted((self.root / "devices").iterdir())
        except INVALID:
            return rows
        for path in folders:
            try:
                item, _, _ = self._registration(path.name)
                if item["expires"] <= time.time():
                    state = "expired"
                elif not item["enabled"]:
                    state = "paused"
                else:
                    state = "blocked" if self._route(item) is None else "ready"
                rows.append(dict(id=item["id"], label=item["label"], state=state))
            except INVALID:
                continue
            if len(rows) > compute_nodes.MAX_WORKERS:
                break
        return rows

    def snapshot(self):
        with self.lock:
            if self.ticket and time.monotonic() >= self.ticket["until"]:
                self.ticket = None
            job = self.job.copy() if self.job else None
            if job and job["state"] == "running":
                job["seconds"] = round(time.monotonic() - self.started, 3)
        return dict(
            devices=self._devices(),
            job=job,
            stopped=self.app.compute._stopped(),
            remote_paused=self.app.team.remote_paused,
        )

    def _recipient(self, device, expected=None):
        if device == "local":
            return None, None
        if not compute_nodes.valid_name(device):
            raise ValueError("Choose a registered document worker.")
        try:
            monitor = self.app.compute
            generation = monitor.stop_generation
            access = self.app.team.remote_access()
            registration = self._registration(device)
            item, revision, _ = registration
            route = self._route(item)
            binding = (access, generation, revision, item["expires"], route)
            if (
                not item["enabled"]
                or item["expires"] <= time.time()
                or route is None
                or (expected is not None and expected != binding)
            ):
                raise ValueError
            return registration, binding
        except INVALID:
            raise ValueError(
                "Document worker access changed or is blocked. Check Compute and Security."
            ) from None

    def _idle(self):
        if self.closed or (self.worker and self.worker.is_alive()):
            raise ValueError("Wait for the current document check to finish.")

    def preview(self, device, path):
        with self.lock:
            self._idle()
            self.ticket = None
            recipient, binding = self._recipient(device)
            label = recipient[0]["label"] if recipient else LOCAL["label"]
            data, digest = _read(self.app.agent.tools.files, path)
            kind = KINDS[Path(path).suffix.lower()]
            document_audit.validate_text(data, kind)
            info = dict(
                id=secrets.token_hex(24),
                device=device,
                label=label,
                kind=kind,
                bytes=len(data),
                sha256=digest,
            )
            # Never retain the file, the SSH credential or the remote registration.
            self.ticket = dict(info=info, binding=binding, path=path, until=time.monotonic() + TTL)
            return info.copy()

    def _audit(self, info, state):
        fields = {k: info[k] for k in ("id", "device", "kind", "bytes")}
        fields["state"] = state
        self.app.agent.database.log_tool("document_check", fields, True, state == "done", state)

    def start(self, id, confirmed):
        if confirmed is not True:
            raise ValueError("Confirm the exact file and destination before running.")
        with self.lock:
            self._idle()
            ticket = self.ticket
            if not ticket or ticket["info"]["id"] != id or time.monotonic() >= ticket["until"]:
                raise ValueError("Preview expired or replaced. Preview the file again.")
            self.ticket = None
            info = ticket["info"]
            self._recipient(info["device"], ticket["binding"])
            data, digest = _read(self.app.agent.tools.files, ticket["path"])
            if digest != info["sha256"] or len(data) != info["bytes"]:
                raise ValueError(STALE)
            self._audit(info, "started")
            self.started = time.monotonic()
            self.cancel = threading.Event()
            self.job = dict(
                id=id,
                device=info["device"],
                label=info["label"],
                kind=info["kind"],
                state="running",
                report=None,
                error="",
                seconds=0,
            )
            self.worker = threading.Thread(
                target=self._process,
                args=(data, info, ticket["binding"]),
                daemon=True,
                name="document-check",
            )
            try:
                self.worker.start()
            except RuntimeError:
                self.job.update(state="failed", error="Unable to start the document check.")
                self._audit(info, "failed")
                raise ValueError("Unable to start the document check.") from None

    def _process(self, data, info, binding):
        started = self.started
        remote = info["device"] != "local"
        checked = 0.0

        def guard(force=False):
            nonlocal checked
            if self.cancel.is_set() or self.closed:
                raise _Cancelled
            if remote:
                lease, generation, revision, expires, _ = binding
                # Check revocation, expiry and file identity before every pipe
                # write, even while the full JSON/role check is rate-limited.
                if (
                    lease.is_set()
                    or self.app.compute.stop_generation != generation
                    or self.app.compute.closed.is_set()
                    or self.app.compute._stopped()
                    or self.app.team.closed
                    or self.app.defense.isolated_here
                    or self.app.agent.tools.policy == "read-only"
                    or time.time() >= expires
                    or compute_nodes._stamp(self.root, info["device"]) != revision
                ):
                    raise _Cancelled
                now = time.monotonic()
                if force or now >= checked:
                    self._recipient(info["device"], binding)
                    checked = now + 0.15

        report = None
        error = ""
        state = "done"
        try:
            recipient, _ = self._recipient(info["device"], binding)
            guard(True)
            report = utility_runner.run(
                self.root,
                data,
                info["kind"],
                info["sha256"],
                recipient,
                guard,
                expected_route=binding[-1] if remote else None,
            )
            guard(True)
        except _Cancelled:
            state = "cancelled"
        except Exception:
            # Never surface remote text, raw exceptions, input or local filenames.
            state = "failed"
            error = (
                "No verified report. Check the PC, access and connection. No retry was sent."
                if remote
                else "The laptop could not verify this document. Try a smaller file."
            )
        finally:
            del data
        with self.lock:
            if self.cancel.is_set():
                state, error = "cancelled", ""
            self.job.update(
                state=state,
                report=report if state == "done" else None,
                error=error,
                seconds=round(time.monotonic() - started, 3),
            )
            try:
                self._audit(info, state)
            except Exception:
                self.job["error"] = "The final audit entry could not be saved."

    def stop(self, id):
        with self.lock:
            if not self.job or self.job["id"] != id or self.job["state"] != "running":
                raise ValueError("That check is no longer running.")
            self.cancel.set()

    def close(self):
        with self.lock:
            self.closed = True
            self.ticket = None
            self.cancel.set()
            worker = self.worker
        if worker and worker.is_alive():
            worker.join(2)


def route(handler, method, path):
    if path != "/api/utilities":
        return False
    if handler.agent_client or handler.path != path:
        raise PermissionError("Only the local operator can run document checks.")
    checks = handler.server.app.utilities
    if method == "POST":
        body = handler._body(maximum=4096)
        action = body.pop("action", None)
        fields = {"preview": {"device", "path"}, "run": {"id", "confirmed"}, "cancel": {"id"}}
        if type(action) is not str or action not in fields or set(body) != fields[action]:
            raise ValueError("Invalid document check request.")
        if action == "preview":
            handler._json(checks.preview(**body))
            return True
        if action == "run":
            checks.start(**body)
        else:
            checks.stop(**body)
    handler._json(checks.snapshot())
    return True
