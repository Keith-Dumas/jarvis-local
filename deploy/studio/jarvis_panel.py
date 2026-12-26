"""One-use owner editor handshake and a cooperative local accelerator lock."""

import asyncio
import contextlib
import fcntl
import os
import re
import secrets
import stat
import time
from pathlib import Path

from aiohttp import web

OWNER = "http://127.0.0.1:8765"
_GRANTS = {}


def issue():
    now = time.monotonic()
    for key, deadline in list(_GRANTS.items()):
        if deadline <= now:
            _GRANTS.pop(key)
    if len(_GRANTS) >= 8:
        raise ValueError("Too many editor opens. Try again in 30 seconds.")
    ticket = secrets.token_hex(32)
    _GRANTS[ticket] = now + 30
    return web.json_response({"grant": ticket})


def shell(request, protected, host):
    h = request.headers
    if (
        request.method != "GET"
        or request.query_string
        or h.get("Host") != host
        or h.get("Origin") not in (None, OWNER)
        or h.get("Sec-Fetch-Mode") != "navigate"
        or h.get("Sec-Fetch-Site") != "same-site"
        or h.get("Sec-Fetch-Dest") != "iframe"
    ):
        return web.Response(status=403)
    # No session data, media, paths or user token in this document.
    response = protected(
        web.Response(
            content_type="text/html",
            text='<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Frame Studio</title><link rel="stylesheet" href="/studio.css">'
            '<link rel="stylesheet" href="/jarvis-panel.css">'
            '<body><p id="connecting" role="status">Connecting to your local editor…</p>'
            '<script type="module" src="/jarvis-panel.js"></script></body></html>',
        )
    )
    response.headers.pop("X-Frame-Options")
    response.headers["Cross-Origin-Resource-Policy"] = "same-site"
    response.headers["Content-Security-Policy"] = response.headers[
        "Content-Security-Policy"
    ].replace("frame-ancestors 'none'", "frame-ancestors " + OWNER)
    return response


def enter(request, root):
    token = request.headers.get("X-Studio-Panel", "")
    if (
        request.query_string
        or request.method != "GET"
        or not re.fullmatch(r"[0-9a-f]{64}", token)
        or _GRANTS.pop(token, 0) <= time.monotonic()
    ):
        raise web.HTTPForbidden()
    return web.FileResponse(root / "ui" / "index.html")


def _open(path, *, create=False):
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(path, flags | (os.O_CREAT if create else 0), 0o600)
    with contextlib.ExitStack() as cleanup:
        file = cleanup.enter_context(os.fdopen(fd, "r+b"))
        st = os.fstat(fd)
        if not (
            stat.S_ISREG(st.st_mode)
            and st.st_nlink == 1
            and st.st_uid == os.getuid()
            and (not create or not st.st_mode & 0o077)
        ):
            raise ValueError("Check the model reservation permissions.")
        cleanup.pop_all()
        return file


def _acquire(file):
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


class ModelAccess:
    """Match JARVIS's active lock and warm-runner signal. Never kill another process."""

    def __init__(self, database=None):
        self.path = (
            str(database or (Path.home() / ".local/share/jarvis/jarvis.sqlite3")) + ".agent.lock"
        )
        self.guard = asyncio.Lock()
        self.parked = self.monitor = self.hold = None

    async def _reserve(self):
        try:
            active = _open(self.path)
        except FileNotFoundError:
            return None  # Standalone installation without an owner runner.
        try:
            if not _acquire(active):
                raise ValueError("JARVIS is answering a request. Try again when it finishes.")
            if self.parked:
                self.monitor.cancel()
                self.parked.close()
                self.parked = None
            with _open(self.path + ".warm", create=True) as warm:
                if not _acquire(warm):
                    os.utime(warm.fileno())
                    end = time.monotonic() + 6
                    while not _acquire(warm):
                        if time.monotonic() > end:
                            raise ValueError("The chat model is still unloading. Please retry.")
                        await asyncio.sleep(0.05)
            return active
        except BaseException:
            active.close()
            raise

    async def _watch(self, studio, file, stamp):
        try:
            while self.parked is file:
                await asyncio.sleep(0.12)
                if os.fstat(file.fileno()).st_mtime_ns == stamp and studio.engine.alive:
                    continue
                async with self.guard:
                    if self.parked is file and studio.engine.alive:
                        await studio.engine.release()
                break
        except (OSError, ValueError, RuntimeError):
            pass
        finally:
            if self.parked is file:
                self.parked = None
            file.close()

    def _finish(self, studio, active):
        if active is None:
            return
        try:
            if studio.engine.alive:
                lease = _open(self.path + ".warm", create=True)
                if _acquire(lease):
                    self.parked = lease
                    stamp = os.fstat(lease.fileno()).st_mtime_ns
                    self.monitor = asyncio.create_task(self._watch(studio, lease, stamp))
                else:
                    lease.close()
        finally:
            active.close()

    async def execute(self, studio, action, callback):
        if self.guard.locked() or studio.busy():
            raise ValueError("Another job is active. Wait for it to finish.")
        async with self.guard:
            active = await self._reserve()
            try:
                result = await callback()
                if action == "run" and studio.busy() and active:
                    retained = active
                    studio.task.add_done_callback(lambda _: self._finish(studio, retained))
                    active = None
                return result
            finally:
                self._finish(studio, active)
