"""Offline coding benchmark weights, independent of the registered agent pool."""

import fcntl
import json
import os
import stat
from pathlib import Path

MODEL = "jarvis-coder-next:latest"
REPO = "bartowski/huihui-ai_Qwen3-Coder-Next-abliterated-GGUF"
REVISION = "4b24fbac95c8496ceb09c3e95d15f9f9d11427d4"
NAME = "huihui-ai_Qwen3-Coder-Next-abliterated-Q4_K_M.gguf"
SIZE = 48556632000
SHA = "8e2dc7bbc8d65b0a2ea8c86586bf71e457c2171f59d726117e13b19dbede305d"
CONTEXT = 32768
REPLY = 8192
CHARACTERS = 65536
MIN_RAM_GIB = 36
STARTUP = 480


def directory():
    return (
        Path(os.environ.get("JARVIS_QWEN4_HOME", "~/.local/share/jarvis-qwen4")).expanduser()
        / "models"
        / "Coder-Next-Q4_K_M"
    )


def provenance(stamp):
    return dict(source=REPO, revision=REVISION, name=NAME, size=SIZE, sha256=SHA, mtime_ns=stamp)


def assets():
    """Check the private installer receipt without scanning 45 GiB on every poll."""
    root = directory()
    runner = root.parent.parent / "runtime/llama-server"
    gguf = root / NAME
    receipt = root / "provenance.json"
    try:
        for path in (root, gguf, receipt):
            info = path.lstat()
            expected = stat.S_ISDIR if path == root else stat.S_ISREG
            if not expected(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                return None
        if not runner.is_file() or not os.access(runner, os.X_OK) or receipt.stat().st_size > 2048:
            return None
        info = gguf.stat()
        if info.st_size != SIZE or json.loads(receipt.read_text()) != provenance(info.st_mtime_ns):
            return None
        return runner, gguf
    except (OSError, ValueError, RecursionError):
        return None


def download_status():
    root = directory()
    try:
        path = root / (NAME + ".partial")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            return None
        # Ranges arrive out of order. File length can overstate progress.
        with (root / ".lock").open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                active = False
            except BlockingIOError:
                active = True
        return dict(bytes=min(info.st_blocks * 512, SIZE), total=SIZE, active=active)
    except OSError:
        return None
