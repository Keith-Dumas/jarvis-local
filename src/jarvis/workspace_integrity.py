"""Read-only, bounded SHA-256 checks on files in the private JARVIS workspace."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from contextlib import ExitStack
from threading import Event
from time import monotonic

from .workspace import Workspace

_LIMIT = 256 * 1024**2
_CHUNK = 256 * 1024
_SECONDS = 4
_CHANGED = "Workspace file changed during the check. Retry with stable files."


def _check(deadline: float, cancel: Event | None):
    if cancel is not None and cancel.is_set():
        raise ValueError("Workspace check cancelled")
    if monotonic() >= deadline:
        raise ValueError("Workspace check timed out. Try smaller files.")


def _signature(fd: int):
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Select a regular, non-hardlinked file")
    if info.st_size > _LIMIT:
        raise ValueError("Workspace checks allow up to 256 MiB per file")
    return info.st_size, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns


def _hash(fd, size, deadline, cancel):
    digest = hashlib.sha256()
    remaining = size
    while True:
        _check(deadline, cancel)
        # One byte past the initial size detects growth without chasing an append.
        block = os.read(fd, min(_CHUNK, remaining + 1))
        if not block:
            if remaining:
                raise ValueError(_CHANGED)
            return {"bytes": size, "sha256": digest.hexdigest()}
        remaining -= len(block)
        if remaining < 0:
            raise ValueError(_CHANGED)
        digest.update(block)


def dispatch(files: Workspace, name: str, arguments: dict, cancel: Event | None = None) -> dict:
    """Check a single file or compare two by length and SHA-256. Return metadata only."""
    deadline = monotonic() + _SECONDS
    _check(deadline, cancel)
    if type(arguments) is not dict:
        raise ValueError("Tool arguments must be an object")
    expected = None
    if name == "workspace_checksum" and set(arguments) in (
        {"path"},
        {"path", "expected_sha256"},
    ):
        paths = [arguments["path"]]
        if "expected_sha256" in arguments:
            expected = arguments["expected_sha256"]
            if type(expected) is not str or not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
                raise ValueError("Expected SHA-256 must have exactly 64 hexadecimal digits")
    elif name == "workspace_compare" and set(arguments) == {"left", "right"}:
        paths = [arguments["left"], arguments["right"]]
    else:
        raise ValueError("Invalid workspace check or arguments")

    for path in paths:
        if type(path) is not str or not path or len(path) > 4000 or os.path.isabs(path):
            raise ValueError("Choose a relative workspace file path")

    try:
        # Pin and size-check both inputs before hashing either one. Reopen both
        # afterwards to detect replacements, including renamed parent directories.
        with ExitStack() as stack:
            inputs = []
            for path in paths:
                fd = stack.enter_context(files.opened(path, os.O_RDONLY | os.O_NOCTTY))
                inputs.append((fd, _signature(fd)))
            results = [_hash(fd, sig[0], deadline, cancel) for fd, sig in inputs]
            for path, (_, before) in zip(paths, inputs, strict=True):
                with files.opened(path, os.O_RDONLY | os.O_NOCTTY) as current:
                    if _signature(current) != before:
                        raise ValueError(_CHANGED)
            _check(deadline, cancel)
    except PermissionError:
        raise PermissionError(
            "Only private regular files inside the workspace are allowed"
        ) from None
    except OSError:
        raise ValueError("Could not open or read the workspace file. Check the path.") from None

    if name == "workspace_compare":
        left, right = results
        return {"left": left, "right": right, "identical": left == right}
    result = results[0]
    if expected is not None:
        result["matches"] = result["sha256"] == expected.lower()
    return result
