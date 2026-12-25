"""Fail-closed Bubblewrap execution of a disposable workspace snapshot."""

from __future__ import annotations

import json
import os
import selectors
import shutil
import signal
import stat
import subprocess
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Event

from .streaming import Cancelled
from .workspace import Workspace


def _python_command(argv):
    """Load build-check modules from the interpreter before exposing the project."""
    python = "/usr/bin/python3"
    if argv[1:3] == ["-m", "py_compile"]:
        # A project-local py_compile.py (or a module it imports) must not run
        # instead of the compiler or report success on a broken file.
        return [python, "-I", "-S", *argv[1:]]
    if len(argv) >= 3 and argv[1] == "-m" and argv[2] in {"unittest", "pytest"}:
        # Isolated mode alone would break imports of tests and local modules.
        # Pin the requested runner first, then restore normal project imports.
        runner = (
            "import importlib,os,runpy,sys; "
            "name=sys.argv.pop(1); importlib.import_module(name); "
            "sys.path.insert(0,os.getcwd()); "
            "runpy.run_module(name,run_name='__main__',alter_sys=True)"
        )
        return [python, "-I", "-B", "-c", runner, *argv[2:]]
    return [python, *argv[1:]]


class CommandSandbox:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace

    @staticmethod
    def validate_rust(argv: list[str]) -> None:
        """The only Rust operation is compiling a workspace entry point."""
        if len(argv) != 2 or argv[0] != "rustc" or not isinstance(argv[1], str):
            raise ValueError("Use rustc with one relative .rs file and no flags")
        path = Path(argv[1])
        if (
            path.is_absolute()
            or ".." in path.parts
            or str(path).startswith(("-", "@"))
            or path.suffix != ".rs"
            or not argv[1].isprintable()
        ):
            raise ValueError("Use rustc with one relative .rs file and no flags")

    @staticmethod
    @contextmanager
    def _rust_mount():
        """Pin only the private compiler directory, never the login home or PATH."""
        if not os.access("/usr/bin/gcc", os.X_OK):
            raise PermissionError("Rust checks require a system gcc linker")
        if os.access("/usr/bin/rustc", os.X_OK):
            yield None  # Already available in the read-only /usr mount.
            return
        home = Workspace(Path.home())
        with home.opened(".local/share/jarvis-rust", os.O_RDONLY | os.O_DIRECTORY) as fd:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise PermissionError("The Rust compiler directory must be private")
            root = Path(f"/proc/self/fd/{fd}")
            for name in ("bin", "lib", "bin/rustc"):
                item = (root / name).lstat()
                expected = stat.S_ISREG if name == "bin/rustc" else stat.S_ISDIR
                if not expected(item.st_mode) or item.st_uid != os.getuid() or item.st_mode & 0o022:
                    raise PermissionError("Invalid private Rust compiler")
            if not os.access(root / "bin/rustc", os.X_OK):
                raise PermissionError("Rust compiler unavailable")
            yield fd

    @classmethod
    def rust_available(cls) -> bool:
        try:
            with cls._rust_mount():
                return True
        except OSError:
            return False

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
        *,
        expected_files: dict[str, str] | None = None,
    ) -> dict:
        cancel = cancel or Event()
        relative = self.workspace.relative(cwd)
        with self.workspace.opened(relative, os.O_RDONLY | os.O_DIRECTORY):
            pass
        base = self.base()
        with (
            tempfile.TemporaryDirectory(prefix="jarvis-command-") as temporary,
            ExitStack() as mounts,
        ):
            pass_fds = ()
            if argv[0] == "rustc":
                self.validate_rust(argv)
                fd = mounts.enter_context(self._rust_mount())
                if fd is None:
                    command = ["/usr/bin/rustc"]
                else:
                    pass_fds = (fd,)
                    base += [
                        "--ro-bind-fd",
                        str(fd),
                        "/rust",
                        "--setenv",
                        "LD_LIBRARY_PATH",
                        "/rust/lib",
                    ]
                    command = ["/rust/bin/rustc", "--sysroot", "/rust"]
                # Keep the same memory and file caps as every other command.
                base += ["--setenv", "MALLOC_ARENA_MAX", "1", "--setenv", "RAYON_NUM_THREADS", "1"]
                command += [
                    "--edition=2021",
                    "--crate-name=jarvis_check",
                    "--crate-type=bin",
                    "-Ccodegen-units=1",
                    "-Cstrip=symbols",
                    "-Clinker=/usr/bin/gcc",
                    "-o",
                    "/tmp/checked",
                    "./" + argv[1],
                ]
            elif argv[0] in {"python", "python3"}:
                command = _python_command(argv)
            else:
                command = ["/usr/bin/" + argv[0], *argv[1:]]
            snapshot = Path(temporary) / "workspace"
            snapshot.mkdir()
            self.workspace.snapshot(snapshot, expected_files=expected_files)
            if cancel.is_set():
                raise Cancelled("Command cancelled")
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
                pass_fds=pass_fds,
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
                **(
                    {"operation": "Rust compile check only, program never run"}
                    if argv[0] == "rustc"
                    else {}
                ),
                "returncode": process.returncode,
                "output": output.decode(errors="replace"),
                "stopped": reason,
                "persistent_changes": False,
                "isolation": "bubblewrap; disposable workspace; no network",
            }
