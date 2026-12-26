"""One bounded Python check in a disposable, offline Bubblewrap namespace."""

import fcntl
import json
import os
import re
import resource
import select
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path("/opt/jarvis-build")
FILE_LIMIT = 128 * 1024
TOTAL_LIMIT = 1024 * 1024
MAX_INPUT = 2 * TOTAL_LIMIT + 32768
MAX_OUTPUT = 12288
MAX_FILES = 64
SECONDS = 25
# Paths are used only as text inside the private workspace. Hidden components,
# aliases, command switches and generated dependency trees are never approved.
COMPONENT = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_\-]{0,79}")
SKIP = frozenset(
    "__pycache__ node_modules venv env site-packages vendor dist build backups temp "
    "tmp output downloads jarvisinbox .git wheels cache".split()
)
SENSITIVE = re.compile(
    r"(?:^|[-_])(?:creds?|credentials?|secrets?|passwords?|passwd|tokens?|api[-_]?keys?|"
    r"private(?:[-_]?keys?)?|keys?|keyring|auth|local[-_]?settings|cookies?|sessions?|"
    r"ssh|id[-_](?:rsa|ed25519)|wallets?)(?:$|[-_])",
    re.I,
)
LITERAL = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|(?:gh[pousr]_|github_pat_|sk-[a-z-]*)[A-Za-z0-9_\-]{18,}|"
    r"(?:AKIA|ASIA)[A-Z0-9]{16}|(?:http|https|postgres(?:ql)?|mysql)://[^/\s:@]+:[^/\s@]+@|"
    r"\bbearer\s+[A-Za-z0-9._~-]{10,}|"
    r"(?:auth(?:orization)?|api[-_]?key|token|passwd|password|secret|private[-_]?key)"
    r"[\"']?\s*(?::\s*str\s*)?[:=]\s*[rubf]{0,2}[\"'][^\"'\r\n]+",
    re.I,
)


def validate_path(path):
    if type(path) is not str or not path.endswith(".py") or len(path) > 180:
        raise ValueError("Choose relative Python file names ending in .py.")
    parts = path[:-3].split("/")
    if len(parts) > 10 or not all(COMPONENT.fullmatch(part) for part in parts):
        raise ValueError("Use simple relative file names with letters, numbers, _ or -.")
    if any(part.lower() in SKIP or SENSITIVE.search(part) for part in parts):
        raise ValueError("Remove generated, private or credential-related files from the selection.")


def validate(data):
    if type(data) is not dict or type(data.get("v")) is not int or data["v"] != 1:
        raise ValueError("Invalid build request.")
    if data.keys() == {"v", "op"} and data["op"] == "health":
        return
    if data.keys() != {"v", "op", "files"} or data["op"] not in ("compile", "test"):
        raise ValueError("Choose a syntax check or unit tests.")
    files = data["files"]
    if type(files) is not dict or not 1 <= len(files) <= MAX_FILES:
        raise ValueError("Select between 1 and 64 Python files.")
    total = 0
    for name, content in files.items():
        validate_path(name)
        if type(content) is not str or re.search(r"[\x00-\x08\x0b\x0e-\x1f\x7f]", content):
            raise ValueError("Choose UTF-8 text files without binary data.")
        size = len(content.encode("utf-8"))
        total += size
        if size > FILE_LIMIT or total > TOTAL_LIMIT:
            raise ValueError("Select up to 128 KiB per file and 1 MiB in total.")
        if LITERAL.search(content):
            raise ValueError("A file may contain credentials. Remove sensitive data before sharing.")
    if data["op"] == "test" and not any(p.rsplit("/", 1)[-1].startswith("test") for p in files):
        raise ValueError("Include a test*.py file or use a syntax check.")


def _unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError
    return dict(pairs)


def parse(raw):
    if len(raw) > MAX_INPUT:
        raise ValueError
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    validate(data)
    return data


# This fixed program receives source only on stdin *after* unsharing namespaces.
# It compiles UTF-8 text in isolation before adding the test directory to sys.path.
BOOTSTRAP = r"""
import importlib.util, json, os, pathlib, resource, sys, unittest
for key, cap in ((resource.RLIMIT_CPU, 20), (resource.RLIMIT_AS, 1024**3),
                 (resource.RLIMIT_NOFILE, 64), (resource.RLIMIT_NPROC, 32),
                 (resource.RLIMIT_FSIZE, 8 * 1024**2), (resource.RLIMIT_CORE, 0)):
    value = min(n for n in (*resource.getrlimit(key), cap) if n != resource.RLIM_INFINITY)
    resource.setrlimit(key, (value, value))
os.umask(0o077)
request = json.load(sys.stdin)
sys.stdin.close()
for name, source in request["files"].items():
    try:
        compile(source, name, "exec", dont_inherit=True)
    except SyntaxError as exc:
        print(f"{name}, line {exc.lineno}: {exc.msg}")
        sys.exit(1)
    path = pathlib.Path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
print(f"Syntax checked for {len(request['files'])} file(s).", flush=True)
if request["op"] == "test":
    sys.path[:0] = ["/work", "/work/src"]
    suite = unittest.TestSuite()
    for name in sorted(request["files"]):
        if not pathlib.Path(name).name.startswith("test"):
            continue
        modname = name[:-3].replace("/", ".")
        spec = importlib.util.spec_from_file_location(modname, name)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[modname] = mod
        spec.loader.exec_module(mod)
        suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(mod))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if not result.wasSuccessful():
        sys.exit(1)
    if result.testsRun <= len(result.skipped):
        print("No tests ran. Check the selected test files and dependencies.")
        sys.exit(3)
print("JARVIS_CHECK_FINISHED")
"""


def command():
    stdlib = f"/usr/lib/python{sys.version_info.major}.{sys.version_info.minor}"
    # Ubuntu amd64. Bind only the interpreter, runtime libraries and stdlib.
    # Deliberately omit /proc, /etc, /home, host /tmp, the SSH account and keys.
    libs = "/usr/lib/x86_64-linux-gnu"
    return [
        "/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--disable-userns",
        "--die-with-parent", "--new-session", "--cap-drop", "ALL",
        "--hostname", "build", "--clearenv", "--setenv", "HOME", "/tmp",
        "--setenv", "PATH", "/usr/bin", "--setenv", "LANG", "C.UTF-8",
        "--ro-bind", "/usr/bin/python3", "/usr/bin/python3",
        "--ro-bind", stdlib, stdlib, "--ro-bind", libs, libs,
        "--symlink", "usr/lib", "/lib", "--symlink", libs, "/lib64",
        "--dev", "/dev", "--remount-ro", "/dev",
        "--size", "67108864", "--tmpfs", "/tmp", "--size", "67108864", "--tmpfs", "/work",
        "--chdir", "/work", "--remount-ro", "/", "--",
        "/usr/bin/python3", "-ISBu", "-c", BOOTSTRAP,
    ]


def _watch(proc, deadline, disconnect):
    events = select.poll()
    out = proc.stdout.fileno()
    events.register(out, select.POLLIN | select.POLLHUP | select.POLLERR)
    if disconnect is not None:
        events.register(disconnect, select.POLLERR | select.POLLHUP | select.POLLNVAL)
    output = bytearray()
    while True:
        if time.monotonic() >= deadline:
            return "timeout", output
        for fd, _ in events.poll(100):
            if fd != out:
                raise InterruptedError
            chunk = os.read(fd, 4096)
            if not chunk:
                try:
                    code = proc.wait(timeout=min(0.1, max(0, deadline - time.monotonic())))
                except subprocess.TimeoutExpired:
                    continue
                if output.startswith(b"bwrap:"):
                    raise OSError
                if code == 0 and output.endswith(b"JARVIS_CHECK_FINISHED\n"):
                    return "passed", output.removesuffix(b"JARVIS_CHECK_FINISHED\n")
                return ("no_tests" if code == 3 else "failed"), output
            output.extend(chunk)
            if len(output) > MAX_OUTPUT:
                return "output_limit", output[:MAX_OUTPUT]


def execute(data, *, disconnect=None):
    validate(data)
    if data["op"] == "health":
        data = {"v": 1, "op": "compile", "files": {"probe.py": "pass\n"}}
    start = time.monotonic()
    with os.fdopen(os.memfd_create("build-input"), "w+b") as packet:
        packet.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())
        packet.seek(0)
        with subprocess.Popen(
            command(), stdin=packet, stderr=subprocess.STDOUT, stdout=subprocess.PIPE,
            start_new_session=True, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        ) as proc:
            try:
                status, raw = _watch(proc, start + SECONDS, disconnect)
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=3)
    output = "".join(
        c if c.isprintable() or c in "\n\t" else " " for c in raw.decode("utf-8", "replace")
    )
    return {"status": status, "output": output, "seconds": round(time.monotonic() - start, 3)}


def handle():
    for p in (ROOT, ROOT / "worker.py", ROOT / "slot.lock", ROOT / "login"):
        info = p.lstat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError
        if p == ROOT:
            if not stat.S_ISDIR(info.st_mode):
                raise PermissionError
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError
    with (ROOT / "slot.lock").open("rb") as slot:
        try:
            fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"v": 1, "error": "busy"}
        request = parse(sys.stdin.buffer.read(MAX_INPUT + 1))
        signal.alarm(SECONDS + 4)
        result = execute(request, disconnect=sys.stdout.fileno())
        if request["op"] == "health":
            return {"v": 1, "ok": result["status"] == "passed"}
        return {"v": 1, "ok": True, "result": result}


def main():
    if (
        len(sys.argv) != 1 or Path(__file__) != ROOT / "worker.py"
        or os.environ.get("SSH_ORIGINAL_COMMAND") or os.environ.get("SSH_TTY") or os.getuid() == 0
    ):
        return 1
    os.environ.clear()
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(8)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.nice(8)
    try:
        reply = handle()
    except (ValueError, RecursionError):
        reply = {"v": 1, "error": "invalid"}
    except Exception:
        reply = {"v": 1, "error": "unavailable"}
    sys.stdout.buffer.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
