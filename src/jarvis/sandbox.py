"""Fail-closed Bubblewrap execution of a disposable workspace snapshot."""

from __future__ import annotations

import json
import os
import selectors
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from threading import Event

from .streaming import Cancelled
from .workspace import Workspace


class CommandSandbox:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace

    @staticmethod
    def base() -> list[str]:
        bwrap = shutil.which("bwrap", path="/usr/bin:/bin")
        prlimit = shutil.which("prlimit", path="/usr/bin:/bin")
        if not bwrap or not prlimit:
            raise PermissionError(
                "Command sandbox unavailable. Install bubblewrap and util-linux; host execution is disabled."
            )
        args = [
            bwrap,
            "--unshare-all",
            "--unshare-user",
            "--die-with-parent",
            "--new-session",
            "--disable-userns",
            "--cap-drop",
            "ALL",
            "--ro-bind",
            "/usr",
            "/usr",
        ]
        for path in ("/bin", "/sbin", "/lib", "/lib64"):
            if Path(path).is_symlink():
                args += ["--symlink", os.readlink(path), path]
            elif Path(path).exists():
                args += ["--ro-bind", path, path]
        return args + [
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--size",
            "67108864",
            "--tmpfs",
            "/tmp",
            "--size",
            "67108864",
            "--tmpfs",
            "/workspace",
            "--dir",
            "/home",
            "--clearenv",
            "--setenv",
            "PATH",
            "/usr/bin:/bin",
            "--setenv",
            "HOME",
            "/tmp",
            "--setenv",
            "LANG",
            "C.UTF-8",
            "--setenv",
            "PYTHONDONTWRITEBYTECODE",
            "1",
            "--remount-ro",
            "/dev",
        ]

    @staticmethod
    def limits() -> list[str]:
        return [
            "/usr/bin/prlimit",
            "--as=536870912",
            "--cpu=20",
            "--nproc=128",
            "--nofile=64",
            "--fsize=8388608",
            "--",
        ]

    def doctor(self) -> tuple[bool, str]:
        try:
            result = subprocess.run(
                self.base() + ["--remount-ro", "/", "--"] + self.limits() + ["/usr/bin/true"],
                capture_output=True,
                timeout=10,
            )
            if result.returncode:
                return False, result.stderr[:1000].decode(errors="replace")
            return True, "Bubblewrap namespaces and resource limits available"
        except (OSError, PermissionError, subprocess.TimeoutExpired) as exc:
            return False, str(exc)

    def run(
        self,
        argv: list[str],
        cwd: str = ".",
        cancel: Event | None = None,
        timeout: float = 30,
        output_limit: int = 20000,
    ) -> dict:
        cancel = cancel or Event()
        relative = self.workspace.relative(cwd)
        with self.workspace.opened(relative, os.O_RDONLY | os.O_DIRECTORY):
            pass
        base = self.base()
        with tempfile.TemporaryDirectory(prefix="jarvis-command-") as temporary:
            snapshot = Path(temporary) / "workspace"
            snapshot.mkdir()
            self.workspace.snapshot(snapshot)
            if cancel.is_set():
                raise Cancelled("Command cancelled")
            command = [
                "/usr/bin/python3" if argv[0] == "python" else "/usr/bin/" + argv[0],
                *argv[1:],
            ]
            bootstrap = (
                "import os,shutil,sys,json; "
                "shutil.copytree('/input','/workspace',dirs_exist_ok=True); "
                "os.chdir('/workspace/' + sys.argv[1]); "
                "argv=json.loads(sys.argv[2]); os.execv(argv[0],argv)"
            )
            args = (
                base
                + ["--ro-bind", str(snapshot), "/input", "--remount-ro", "/", "--"]
                + self.limits()
                + ["/usr/bin/python3", "-I", "-c", bootstrap, relative, json.dumps(command)]
            )
            process = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            )
            output = bytearray()
            reason = None
            deadline = time.monotonic() + timeout
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    while True:
                        if cancel.is_set():
                            reason = "cancelled"
                            break
                        if time.monotonic() >= deadline:
                            reason = "timeout"
                            break
                        ready = selector.select(0.1)
                        if ready:
                            data = os.read(process.stdout.fileno(), 4096)
                            if not data:
                                break
                            remaining = output_limit - len(output)
                            output.extend(data[:remaining])
                            if len(data) > remaining:
                                reason = "output limit"
                                break
                        elif process.poll() is not None:
                            break
            finally:
                # The private PID namespace also reaps descendants if its init exits.
                if reason is None:
                    try:
                        process.wait(timeout=0.2)
                    except subprocess.TimeoutExpired:
                        pass
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
                process.stdout.close()
            if cancel.is_set():
                raise Cancelled("Command cancelled")
            return {
                "returncode": process.returncode,
                "output": output.decode(errors="replace"),
                "stopped": reason,
                "persistent_changes": False,
                "isolation": "bubblewrap; disposable workspace; no network",
            }
