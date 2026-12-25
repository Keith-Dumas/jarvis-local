"""One restricted document check, via stdin and stdout only. Linux, Python 3.11+."""

import fcntl
import hashlib
import hmac
import importlib.util
import json
import os
import re
import resource
import signal
import stat
import sys
import time
from pathlib import Path

ROOT = Path.home() / ".local/share/jarvis-utilities"
DEADLINE = 30
CPU_SECONDS = 20
ADDRESS_SPACE = 384 * 1024**2
HEX = re.compile(r"[0-9a-f]{64}")


def limits():
    # Bound input waits as well as the computation. Never increase inherited limits.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(DEADLINE)
    for name, cap in (
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_AS, ADDRESS_SPACE),
        (resource.RLIMIT_CPU, CPU_SECONDS),
    ):
        value = min(n for n in (*resource.getrlimit(name), cap) if n != resource.RLIM_INFINITY)
        resource.setrlimit(name, (value, value))
    os.nice(10)


def fields(raw, expected):
    # Tuples distinguish objects from arrays, including an array of key-value pairs.
    pairs = json.loads(raw.decode("ascii"), object_pairs_hook=tuple)
    if type(pairs) is not tuple or len(pairs) != len(expected):
        raise ValueError
    result = dict(pairs)
    if (
        result.keys() != expected
        or type(result["version"]) is not int
        or result["version"] != 1
        or not HEX.fullmatch(result["token"])
    ):
        raise ValueError
    return result


def private(info):
    if (
        not stat.S_ISREG(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
    ):
        raise ValueError


def permit(directory):
    fd = os.open("permit.json", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
    with os.fdopen(fd, "rb") as file:
        private(os.fstat(fd))
        raw = file.read(1025)
    if len(raw) > 1024:
        raise ValueError
    grant = fields(raw, {"version", "token", "hub_ip", "expires"})
    peer = os.environ.get("SSH_CONNECTION", "").split()
    if (
        len(peer) != 4
        or peer[0] != grant["hub_ip"]
        or type(grant["expires"]) is not int
        or not time.time() < grant["expires"] < 4102444800
    ):
        raise ValueError
    return grant


def engine(directory):
    for name in ("worker.py", "document_audit.py"):
        private(os.stat(name, dir_fd=directory, follow_symlinks=False))
    spec = importlib.util.spec_from_file_location("document_audit", ROOT / "document_audit.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def request(source, grant, maximum):
    raw = source.readline(1025)
    if len(raw) > 1024 or not raw.endswith(b"\n"):
        raise ValueError
    header = fields(raw, {"version", "token", "kind", "size", "sha256"})
    size = header["size"]
    if (
        not hmac.compare_digest(header["token"], grant["token"])
        or header["kind"] not in ("text", "jsonl")
        or type(size) is not int
        or not 0 <= size <= maximum
        or not HEX.fullmatch(header["sha256"])
    ):
        raise ValueError
    # Receive exactly one document. EOF is mandatory, even for an empty one.
    data = source.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != header["sha256"]:
        raise ValueError
    return header, data


def check(directory):
    info = os.fstat(directory)
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError
    fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
    grant = permit(directory)
    # A half-open request cannot hold the lock beyond the grant or total deadline.
    remaining = min(grant["expires"] - time.time(), signal.getitimer(signal.ITIMER_REAL)[0])
    if remaining <= 0:
        raise ValueError
    signal.setitimer(signal.ITIMER_REAL, remaining)
    module = engine(directory)
    header, data = request(sys.stdin.buffer, grant, module.MAX_BYTES)
    if permit(directory) != grant:
        raise ValueError
    kind = header["kind"]
    report = module.inspect_text(data, kind)
    checked = module.validate_report(report, kind, len(data), header["sha256"])
    output = json.dumps(checked, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    if len(output) > 4096 or not os.path.samestat(info, ROOT.lstat()) or permit(directory) != grant:
        raise ValueError
    sys.stdout.buffer.write(output)
    sys.stdout.buffer.flush()


def main():
    os.umask(0o077)
    sys.dont_write_bytecode = True
    limits()
    if (
        len(sys.argv) != 1
        or Path(__file__) != ROOT / "worker.py"
        or os.environ.get("SSH_ORIGINAL_COMMAND")
        or os.environ.get("SSH_TTY")
    ):
        raise ValueError
    directory = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        check(directory)
    finally:
        os.close(directory)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Failure output is deliberately empty. No parser, path or payload details.
        sys.exit(1)
