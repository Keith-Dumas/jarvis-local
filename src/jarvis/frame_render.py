"""Owner-only, text-to-image handoff. No history, gallery or ComfyUI proxy."""

import fcntl
import http.client
import json
import math
import re
import secrets
import struct
import threading
import time
from contextlib import closing

from .warm_runner import release_idle

SIZES = ((1024, 1024), (768, 768), (1152, 768), (768, 1152))
_MAX_PNG = 8 * 1024 * 1024
_IMAGE = re.compile(r"Studio_[0-9a-f]{16}_[0-9]+_?\.png")
_POLL = 0.85
_LIMIT = 3600
_TERMINAL = ("done", "cancelled", "error")


def _connection(timeout):
    return http.client.HTTPConnection("127.0.0.1", 8177, timeout=timeout)


def _call(action, token=None, **body):
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    raw = None
    if token:
        headers.update({"X-Studio-Token": token, "Content-Type": "application/json"})
        raw = json.dumps(body, ensure_ascii=False).encode()
    with closing(_connection(22 if action == "release" else 5)) as conn:
        conn.request("POST" if token else "GET", "/api/jarvis-" + action, raw, headers)
        with conn.getresponse() as response:
            if (
                response.status != 200
                or response.headers.get_content_type() != "application/json"
                or response.getheader("Content-Encoding", "identity") != "identity"
            ):
                raise ValueError
            raw = response.read(8193)
            if len(raw) > 8192:
                raise ValueError
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError
            return result


def _read_png(name, size):
    if not _IMAGE.fullmatch(name):
        raise ValueError
    with closing(_connection(6)) as conn:
        conn.request("GET", "/file/" + name, headers={"Accept-Encoding": "identity"})
        with conn.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != "image/png":
                raise ValueError
            raw = response.read(_MAX_PNG + 1)
            if (
                not 24 <= len(raw) <= _MAX_PNG
                or not raw.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
                or struct.unpack(">II", raw[16:24]) != size
            ):
                raise ValueError
            return raw


def _check(row, count):
    status = row.get("status")
    names = row.get("images")
    progress = row.get("progress")
    if (
        status not in ("queued", "running", *_TERMINAL)
        or not isinstance(names, list)
        or len(names) > count
        or any(not isinstance(name, str) or not _IMAGE.fullmatch(name) for name in names)
        or len(set(names)) != len(names)
        or (status == "done" and len(names) != count)
        or (
            progress is not None
            and (
                type(progress) not in (int, float)
                or not 0 <= progress <= 1
                or not math.isfinite(progress)
            )
        )
    ):
        raise ValueError
    return status, tuple(names), progress


class Renderer:
    """One active render, with only its verified output names retained in memory."""

    def __init__(self, app):
        self.app = app
        self.key = None
        self._pending = None
        self.stop = threading.Event()
        self.result = {}
        self.images = ()
        self.size = None

    def start(self, fields):
        from .prompt_studio import FRAME_MODELS, _text

        app = self.app
        if app.agent.tools.policy == "read-only":
            raise PermissionError("Image creation is disabled in read-only mode.")
        width, height = fields["width"], fields["height"]
        if (
            fields["model"] not in FRAME_MODELS["image"]
            or type(width) is not int
            or type(height) is not int
            or (width, height) not in SIZES
            or type(fields["count"]) is not int
            or not 1 <= fields["count"] <= 8
        ):
            raise ValueError("Choose an image model, size and 1–8 images.")
        prompt = _text(fields["prompt"], 2000)
        negative = "" if fields["negative"] == "" else _text(fields["negative"], 2000)
        if any(k and (k in prompt or k in negative) for k in (app.token, app.agent_token)):
            raise ValueError("Remove credentials from the prompt.")
        with app.lock, app.team.lock:
            if app.team.closed or app.active or app.team.running or app.shared_chat.busy():
                raise ValueError("Finish the current chat or task first.")
            with app.approvals.lock:
                if app.approvals.pending:
                    raise ValueError("Finish the pending approval first.")
            key = secrets.token_hex(16)
            stop = threading.Event()
            # The single chat worker owns both preloads and rendering. Reserve a
            # turn behind any existing load without interrupting it. Only the
            # key enters the executor so stopping can discard the prompt now.
            try:
                app.executor.submit(self._run, key)
            except (OSError, RuntimeError):
                stop.set()
                raise ValueError("Image creation is unavailable. Try again.") from None
            app.active = "render-" + key
            self._pending = dict(fields, prompt=prompt, negative=negative)
            self.key, self.stop, self.images, self.size = key, stop, (), (width, height)
            self.result = dict(
                status="queued",
                total=fields["count"],
                completed=0,
                progress=None,
                message="Waiting for the chat model to finish loading…"
                if app.loading
                else "Starting Frame Studio…",
            )
            return {"id": key}

    def _run(self, key):
        from .prompt_studio import prepare_editor

        app = self.app
        with app.lock:
            if self.key != key or self._pending is None or app.active != "render-" + key:
                return
            fields, self._pending = self._pending, None
            stop = self.stop
            self.result.update(message="Starting Frame Studio…")
        status = "error"
        message = "Frame Studio is unavailable. Check its installation and try again."
        try:
            if stop.is_set():
                status, message = "cancelled", "Cancelled."
                return
            if app.agent.tools.policy == "read-only":
                message = "Image creation is disabled in read-only mode."
                return
            if app.loading or app.team.closed:
                message = "The laptop is unavailable. Try again shortly."
                return
            prepare_editor()
            session = _call("session")
            token = session.get("token")
            if (
                session.get("version") != 1
                or type(token) is not str
                or not re.fullmatch("[a-f0-9]{64}", token)
            ):
                raise ValueError
            if session.get("busy") is not False:
                message = "Frame Studio is busy. Wait for the existing job to finish."
                return
            message = "The local model is busy. Finish its task and try again."
            app.learning.yield_to_chat()
            database = app.agent.settings.database
            with open(str(database) + ".agent.lock", "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with app.lock:
                    self.result.update(message="Switching to the image model…")
                if stop.is_set():
                    status, message = "cancelled", "Cancelled."
                    return
                app.warm.drop()
                release_idle(database)
                if stop.is_set():
                    status, message = "cancelled", "Cancelled."
                    return
                message = "Frame Studio could not start this image. Check the selected model."
                try:
                    if _call("run", token, ticket=key, **fields).get("started") is not True:
                        raise ValueError
                    message = "Could not confirm progress. Check Frame Studio before trying again."
                    status, message = self._watch(key, token, fields["count"], stop)
                except (OSError, ValueError, http.client.HTTPException):
                    # A lost receipt doesn't mean submission failed. Never resubmit or
                    # cancel by model name. Studio rejects an unbound or stale ticket.
                    _call("cancel", token, ticket=key)
                    cleanup_limit = time.monotonic() + 5
                    while time.monotonic() < cleanup_limit:
                        if _call("status", token, ticket=key).get("status") in _TERMINAL:
                            _call("release", token, ticket=key)
                            break
                        time.sleep(_POLL)
        except Exception:
            # Never surface downstream errors containing prompt text, paths or credentials.
            pass
        finally:
            with app.lock:
                if self.key == key:
                    self.result.update(status=status, message=message)
                    if app.active == "render-" + key:
                        app.active = None

    def _watch(self, key, token, count, stop):
        end = time.monotonic() + _LIMIT
        cancelling = False
        failures = 0
        while True:
            if not cancelling and (stop.is_set() or time.monotonic() >= end):
                _call("cancel", token, ticket=key)
                cancelling = True
                end = time.monotonic() + 60
            elif cancelling and time.monotonic() >= end:
                raise ValueError
            try:
                row = _call("status", token, ticket=key)
                failures = 0
            except (OSError, http.client.HTTPException):
                failures += 1
                if failures > 2:
                    raise
                time.sleep(_POLL)
                continue
            status, names, progress = _check(row, count)
            terminal = status in _TERMINAL
            with self.app.lock:
                self.images = names
                self.result.update(
                    status="running",
                    progress=progress,
                    completed=len(names),
                    message="Releasing the image model…"
                    if terminal
                    else "Stopping…"
                    if cancelling
                    else "Generating locally…",
                )
            if terminal:
                message = {
                    "done": "Saved to ~/FrameStudio/Outputs.",
                    "error": "Rendering failed. Check the model and free GPU memory in Frame Studio.",
                    "cancelled": "Cancelled. Finished images are still saved.",
                }[status]
                try:
                    if _call("release", token, ticket=key).get("released") is not True:
                        raise ValueError
                except (OSError, ValueError, http.client.HTTPException):
                    message += " Check Frame Studio before loading another model."
                return status, message
            if cancelling:
                time.sleep(_POLL)
            else:
                stop.wait(_POLL)

    def _verify(self, key):
        if not self.key or key != self.key:
            raise ValueError("This image job is no longer current.")

    def status(self, key, cancel=False):
        with self.app.lock:
            self._verify(key)
            if cancel and self.result["status"] not in _TERMINAL:
                self.stop.set()
                if self._pending is not None:
                    self._pending = None
                    self.result.update(status="cancelled", message="Cancelled.")
                    if self.app.active == "render-" + key:
                        self.app.active = None
                else:
                    self.result.update(message="Stopping…")
            return self.result.copy()

    def image(self, key, index):
        with self.app.lock:
            self._verify(key)
            if type(index) is not int or not 0 <= index < len(self.images):
                raise ValueError("Choose a completed image.")
            name, size = self.images[index], self.size
        try:
            return _read_png(name, size)
        except (OSError, ValueError, http.client.HTTPException):
            raise ValueError("Preview unavailable. Check ~/FrameStudio/Outputs.") from None
