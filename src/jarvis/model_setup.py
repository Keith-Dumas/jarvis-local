"""First-run local model provisioning. Only a signed-in owner can request a download."""

import http.client
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

from . import model_advisor
from .runtime import memory_snapshot

DEFAULT = "http://127.0.0.1:11434"
BINARY = Path("/usr/lib/jarvis-local/engine/bin/ollama")
# Minimum total memory, free memory, and an explicit Linux model tag.
STARTERS = (
    (4, 2, model_advisor.TINY),
    (7, 3, model_advisor.SMALL),
    (11, 5, model_advisor.LIGHT),
    (20, 9, model_advisor.MID),
)


def options(memory, disk, *, retained="", progress=0, ready=False):
    total = memory.get("total_gib") or 0
    available = memory.get("available_gib") or 0
    choices = []
    for minimum, free, item in STARTERS:
        remaining = max(0, item.size_gb * 1e9 - (progress if retained == item.tag else 0))
        if total >= minimum and (disk >= remaining + 2**30 or ready and retained == item.tag):
            choices.append(
                dict(
                    tag=item.tag,
                    name=item.name,
                    gb=item.size_gb,
                    quant=item.quant,
                    fits=available >= free,
                )
            )
    return choices


def _local():
    return http.client.HTTPConnection("127.0.0.1", 11434, timeout=2)


def _available():
    conn = _local()
    try:
        conn.request("GET", "/api/version")
        r = conn.getresponse()
        body = json.loads(r.read(4096))
        return r.status == 200 and isinstance(body, dict) and bool(body.get("version"))
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        return False
    finally:
        conn.close()


class ModelSetup:
    def __init__(self, settings):
        self.enabled = settings.ollama_url == DEFAULT
        self.home = settings.home
        self.bundled = self.enabled and BINARY.is_file() and os.access(BINARY, os.X_OK)
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.transport = self.thread = self.engine = None
        self.bytes_done = 0
        self.closed = False
        self.result = dict(phase="idle", tag="", message="")
        self.marker = self.home / "desktop-local-engine"
        if self.bundled and self.marker.is_file():
            self._begin("", restore=True)

    def pending(self):
        with self.lock:
            return self.result["phase"] in {"starting", "downloading"}

    def snapshot(self):
        memory = memory_snapshot()
        storage = Path.home() / ".ollama" / "models" if self.bundled else self.home
        disk = (
            shutil.disk_usage(storage if storage.is_dir() else self.home).free
            if self.enabled
            else 0
        )
        with self.lock:
            choices = (
                options(
                    memory,
                    disk,
                    retained=self.result["tag"],
                    progress=self.bytes_done,
                    ready=self.result["phase"] == "ready",
                )
                if self.enabled
                else []
            )
            best = next((x["tag"] for x in reversed(choices) if x["fits"]), None)
            return dict(
                **self.result,
                choices=choices,
                recommended=best,
                ram=round(memory.get("total_gib") or 0, 1),
                bundled=self.bundled,
                managed=self.engine is not None and self.engine.poll() is None,
                enabled=self.enabled,
            )

    def start(self, tag):
        if not isinstance(tag, str) or not any(c["tag"] == tag for c in self.snapshot()["choices"]):
            raise ValueError("Choose a local model that fits this PC and its free disk space.")
        return self._begin(tag)

    def _begin(self, tag, restore=False):
        with self.lock:
            if self.closed or self.thread and self.thread.is_alive():
                raise ValueError("Local setup is already working. Wait a moment or cancel it.")
            if self.result["tag"] != tag:
                self.bytes_done = 0
            self.cancel.clear()
            self.result = dict(
                phase="starting", tag=tag, message="Checking the local model engine…"
            )
            self.thread = threading.Thread(target=self._run, args=(tag, restore), daemon=True)
            self.thread.start()

    def _update(self, phase, message, **values):
        with self.lock:
            self.bytes_done = max(self.bytes_done, values.get("downloaded", 0))
            self.result = dict(phase=phase, message=message, tag=self.result["tag"], **values)

    def _ensure_engine(self):
        if _available():
            return True
        if not self.bundled:
            return False
        # Never read a command or path from the browser. Keep an existing system
        # Ollama in charge and only stop the exact subprocess we own.
        if self.engine is None or self.engine.poll() is not None:
            self.engine = subprocess.Popen(
                [str(BINARY), "serve"],
                cwd=self.home,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                umask=0o077,
                env={
                    "HOME": str(Path.home()),
                    "PATH": "/usr/bin:/bin",
                    "OLLAMA_HOST": "127.0.0.1:11434",
                    "OLLAMA_NO_CLOUD": "1",
                    "OLLAMA_KEEP_ALIVE": "0",
                    "OLLAMA_NUM_PARALLEL": "1",
                    "OLLAMA_MAX_LOADED_MODELS": "1",
                    "OLLAMA_CONTEXT_LENGTH": "4096",
                },
            )
        end = time.monotonic() + 15
        while not self.cancel.wait(0.15) and time.monotonic() < end:
            if self.engine.poll() is not None:
                return False
            if _available():
                return True
        return False

    def _pull(self, tag):
        conn = _local()
        try:
            conn.connect()
            with self.lock:
                self.transport = conn.sock
            conn.sock.settimeout(75)
            if self.cancel.is_set():
                return
            self._update("downloading", "Getting the model manifest…")
            conn.request(
                "POST",
                "/api/pull",
                json.dumps({"model": tag, "stream": True}),
                {"Content-Type": "application/json"},
            )
            reply = conn.getresponse()
            if reply.status != 200:
                raise ValueError
            while not self.cancel.is_set():
                line = reply.readline(16385)
                if not line or len(line) > 16384:
                    raise ValueError
                row = json.loads(line)
                if not isinstance(row, dict) or "error" in row:
                    raise ValueError
                if row.get("status") == "success":
                    self._update("ready", "Download verified. Your model is ready.")
                    return
                total, done = row.get("total"), row.get("completed")
                if type(total) is int and type(done) is int and 0 <= done <= total and total > 0:
                    self._update(
                        "downloading", "Downloading model files…", downloaded=done, total=total
                    )
                elif "verif" in str(row.get("status", "")):
                    self._update("downloading", "Verifying the download…")
        finally:
            with self.lock:
                self.transport = None
            conn.close()

    def _run(self, tag, restore):
        try:
            if not self._ensure_engine():
                self._update(
                    "error",
                    "Could not reach local Ollama. Start it or reopen the desktop app and try again.",
                )
            elif restore:
                self._update("idle", "")
            elif not self.cancel.is_set():
                if self.engine and self.engine.poll() is None and not self.marker.exists():
                    self.marker.touch(mode=0o600, exist_ok=False)
                self._pull(tag)
        except (OSError, ValueError, RecursionError, http.client.HTTPException):
            self._update(
                "error",
                "Setup was interrupted. Check your connection and free disk space, then retry.",
            )
        finally:
            if self.cancel.is_set():
                self._update("stopped", "Stopped. Retry to resume available partial files.")

    def stop(self):
        with self.lock:
            if self.result["phase"] not in ("starting", "downloading"):
                return
            self.cancel.set()
            sock = self.transport
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def close(self):
        with self.lock:
            self.closed = True
        self.stop()
        if self.thread:
            self.thread.join(timeout=5)
        if self.engine and self.engine.poll() is None:
            self.engine.terminate()
            try:
                self.engine.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.engine.kill()
                self.engine.wait()
