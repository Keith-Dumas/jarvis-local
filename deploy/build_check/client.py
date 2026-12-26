"""Owner-only preview and pinned transfer of selected Python source files."""

import hashlib
import hmac
import importlib.util
import json
import os
import re
import stat
import subprocess
from pathlib import Path

from jarvis import research_node as transport

# Load the exact validator also copied to the dedicated, isolated worker.
_spec = importlib.util.spec_from_file_location(
    "_build_protocol", Path(__file__).with_name("worker.py")
)
protocol = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(protocol)


class _Cancel:
    def __init__(self, cancel):
        self.cancel = cancel
        home = Path(os.environ.get("JARVIS_HOME", "~/.local/share/jarvis")).expanduser()
        self.stop = home / "compute-hub/compute-stop"

    def is_set(self):
        if self.cancel is not None and self.cancel.is_set():
            return True
        try:
            self.stop.lstat()
        except FileNotFoundError:
            return False
        except OSError:
            pass
        return True


def _read(workspace, name):
    try:
        with workspace.opened(name) as fd:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Only regular Python files can be checked.")
            if info.st_size > protocol.FILE_LIMIT:
                raise ValueError("Select files of 128 KiB or less.")
            with os.fdopen(os.dup(fd), "rb") as stream:
                raw = stream.read(protocol.FILE_LIMIT + 1)
            if info.st_size != len(raw) or info.st_ctime_ns != os.fstat(fd).st_ctime_ns:
                raise ValueError("A selected file changed. Preview the selection again.")
            return raw.decode("utf-8")
    except UnicodeError:
        raise ValueError("Select only Python files encoded as UTF-8.") from None
    except OSError:
        raise ValueError("Check that every file exists in the project and is not a link.") from None


def _selection(workspace, paths, mode):
    if type(paths) is not list or not 1 <= len(paths) <= protocol.MAX_FILES:
        raise ValueError("Select between 1 and 64 Python files.")
    if mode not in ("compile", "test"):
        raise ValueError("Choose a syntax check or unit tests.")
    for name in paths:
        protocol.validate_path(name)
    if len(set(paths)) != len(paths):
        raise ValueError("Select each file once.")
    files = {}
    rows = []
    size = 0
    for name in sorted(paths):
        text = _read(workspace, name)
        raw = text.encode()
        size += len(raw)
        if size > protocol.TOTAL_LIMIT:
            raise ValueError("Select up to 1 MiB in total.")
        files[name] = text
        rows.append({"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
    data = {"v": 1, "op": mode, "files": files}
    protocol.validate(data)
    manifest = {"mode": mode, "bytes": size, "files": rows}
    encoded = json.dumps(manifest, separators=(",", ":"), sort_keys=True).encode()
    manifest["digest"] = hashlib.sha256(encoded).hexdigest()
    return manifest, data


def preview(workspace, paths, mode="compile"):
    """Local only, no contact with the worker."""
    return _selection(workspace, paths, mode)[0]


def _request(data, cancel, timeout):
    stop = _Cancel(cancel)
    reply = None
    if not stop.is_set():
        try:
            reply = transport._wire(data, stop, timeout, build=True)
        except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
            pass
    if stop.is_set():
        raise ValueError("Build check stopped. Resume remote access and Compute to try again.")
    if type(reply) is dict and type(reply.get("v")) is int and reply["v"] == 1:
        if reply.get("ok") is True:
            return reply
        if reply.get("error") == "busy":
            raise ValueError("Another project is being checked. Wait for it to finish.")
    raise ValueError("The build PC is unavailable. Check the connection and worker installation.")


def health(cancel=None):
    """Run the worker's built-in syntax probe without transferring a file."""
    try:
        return _request({"v": 1, "op": "health"}, cancel, 5).keys() == {"v", "ok"}
    except ValueError:
        return False


def run(workspace, paths, mode, digest, cancel=None):
    """The caller must obtain explicit approval for this exact preview first."""
    if type(digest) is not str or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Preview the project and approve this run first.")
    manifest, data = _selection(workspace, paths, mode)
    if not hmac.compare_digest(manifest["digest"], digest):
        raise ValueError("The files or check changed. Preview the selection again.")
    reply = _request(data, cancel, protocol.SECONDS + 14)
    result = reply.get("result")
    if (
        reply.keys() != {"v", "ok", "result"}
        or type(result) is not dict
        or result.keys() != {"status", "output", "seconds"}
        or result["status"] not in ("passed", "failed", "no_tests", "timeout", "output_limit")
        or type(result["seconds"]) not in (int, float)
        or not 0 <= result["seconds"] < protocol.SECONDS + 10
        or type(result["output"]) is not str
        or len(result["output"]) > protocol.MAX_OUTPUT
        or any(not c.isprintable() and c not in "\t\n" for c in result["output"])
    ):
        raise ValueError("The build PC returned an invalid report. Check the worker version.")
    return result


def main():
    import argparse
    import sys

    from jarvis.workspace import Workspace

    parser = argparse.ArgumentParser(description="Preview a Python check on the build PC.")
    parser.add_argument("project", type=Path)
    parser.add_argument("paths", nargs="+", help="Exact Python files relative to this project")
    parser.add_argument("--mode", choices=("compile", "test"), default="compile")
    parser.add_argument("--approve", metavar="DIGEST", help="Send the exact preview this one time")
    opt = parser.parse_args()
    if not opt.project.is_dir() or opt.project.is_symlink():
        parser.error("Choose a project directory without a symlink.")
    workspace = Workspace(opt.project)
    try:
        if opt.approve is None:
            result = preview(workspace, opt.paths, opt.mode)
        else:
            result = run(workspace, opt.paths, opt.mode, opt.approve)
        print(json.dumps(result, indent=2))
        return int(result.get("status", "passed") != "passed")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
