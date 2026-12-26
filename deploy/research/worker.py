"""One public query per forced SSH command. No listener, transcript or persistent cache."""

import fcntl
import importlib.util
import json
import os
import resource
import select
import signal
import stat
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

ROOT = Path("/opt/jarvis-research")
MAX_INPUT = 64 * 1024
MAX_OUTPUT = 256 * 1024
SLOTS = ("slot0.lock", "slot1.lock")
OWNER = 0
CONTRACT = {"v": 2, "provider": "duckduckgo"}


class Busy(Exception):
    pass


def limits():
    # Apply before reading the SSH pipe or importing the installed helpers.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(4)
    for kind, maximum in (
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_AS, 384 * 1024**2),
        (resource.RLIMIT_CPU, 24),
        (resource.RLIMIT_NOFILE, 64),
    ):
        cap = min(x for x in (*resource.getrlimit(kind), maximum) if x != resource.RLIM_INFINITY)
        resource.setrlimit(kind, (cap, cap))
    os.nice(5)


def trusted(path, *, directory=False):
    entry = path.lstat()
    if entry.st_uid != OWNER or entry.st_mode & 0o022:
        raise PermissionError
    if directory:
        if not stat.S_ISDIR(entry.st_mode):
            raise PermissionError
    elif not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
        raise PermissionError


def provider():
    # This directory and all its files belong to root. The worker account
    # cannot replace helpers, change the active slots or install Python code.
    trusted(ROOT, directory=True)
    for name in ("worker.py", "login", "web_search.py", "web_research.py", "page_read.py", *SLOTS):
        trusted(ROOT / name)
    spec = importlib.util.spec_from_file_location("_public_search", ROOT / "web_search.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if getattr(module, "SEARCH_PROVIDER", None) != CONTRACT["provider"]:
        raise ValueError
    module._module("page_read")
    module._module("web_research")
    return module


@contextmanager
def slot():
    for name in SLOTS:
        with (ROOT / name).open("rb") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            yield
            return
    raise Busy


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def parse(raw, web):
    if len(raw) > MAX_INPUT:
        raise ValueError
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if (
        type(data) is not dict
        or type(data.get("v")) is not int
        or data["v"] != CONTRACT["v"]
        or data.get("provider") != CONTRACT["provider"]
    ):
        raise ValueError
    op = data.get("op")
    if op == "health" and data.keys() == {"v", "provider", "op"}:
        return data
    if op == "research":
        if (
            data.keys() != {"v", "provider", "op", "query", "budget", "seconds"}
            or type(data["seconds"]) is not int
            or not 1 <= data["seconds"] <= 60
            or type(data["budget"]) is not int
            or not 512 <= data["budget"] <= web.RESEARCH_EVIDENCE
        ):
            raise ValueError
    elif op != "search" or data.keys() != {"v", "provider", "op", "query"}:
        raise ValueError
    data["query"] = web.validate_query(data["query"])
    return data


def watch(cancel):
    # stdin EOF is normal. The peer must still have a reader for the response.
    output = select.poll()
    output.register(sys.stdout.fileno(), select.POLLERR | select.POLLHUP | select.POLLNVAL)

    def stop(*_):
        # Search and page subprocesses poll the event and reap children.
        # Bound cleanup even if a parser is stalled.
        cancel.set()
        signal.alarm(2)

    signal.signal(signal.SIGHUP, stop)
    signal.signal(signal.SIGTERM, stop)
    if output.poll(0):
        stop()
    else:

        def monitor():
            if output.poll():
                stop()

        threading.Thread(target=monitor, daemon=True).start()


def _manual(web, data):
    # Offline reference answers are eligible only for a versioned,
    # preselected public manual. The worker uses no query history.
    try:
        path = ROOT / "doc_index.py"
        trusted(path)
        spec = importlib.util.spec_from_file_location("_manual_lookup", path)
        index = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(index)
        rows = index.lookup(data["query"])
        if rows:
            packet = web._module("web_research")._packet(rows, 1, data["budget"])
            if packet["stats"]["pages"] == len(rows):
                return packet
    except (ImportError, OSError, ValueError, RecursionError, PermissionError):
        pass
    return None


def lookup(web, data, cancel):
    if data["op"] == "search":
        rows = web.search(data["query"], cancel=cancel)
        web.context(rows)
        return rows
    packet = _manual(web, data) or web.research(
        data["query"], budget=data["budget"], seconds=data["seconds"], cancel=cancel
    )
    # Send data fields only. The hub validates links again, assigns citation
    # IDs and creates its own instructions and comparison statistics.
    records = json.loads(packet["evidence"].split("\n", 1)[1])
    return {
        "queries": packet["stats"]["queries"],
        "rows": [{k: row[k] for k in ("title", "url", "read", "excerpt")} for row in records],
    }


def encode(value):
    line = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(line) + 1 > MAX_OUTPUT:
        raise ValueError
    return line + b"\n"


def handle(cancel):
    web = provider()
    # Only advertise readiness after checking the installed helpers. The
    # controller sends no input until it sees this exact provider and version.
    sys.stdout.buffer.write(encode({**CONTRACT, "ready": True}))
    sys.stdout.buffer.flush()
    try:
        data = parse(sys.stdin.buffer.read(MAX_INPUT + 1), web)
    except (ValueError, RecursionError):
        return encode({"v": CONTRACT["v"], "ok": False, "error": "invalid"})
    if data["op"] == "health":
        return encode({**CONTRACT, "ok": True})
    signal.alarm(data.get("seconds", 6) + 4)
    with slot():
        watch(cancel)
        if cancel.is_set():
            raise InterruptedError
        result = lookup(web, data, cancel)
        return encode({**CONTRACT, "ok": True, "result": result})


def main():
    if (
        len(sys.argv) != 1
        or Path(__file__) != ROOT / "worker.py"
        or os.environ.get("SSH_ORIGINAL_COMMAND")
        or os.environ.get("SSH_TTY")
    ):
        return 1
    os.environ.clear()
    limits()
    cancel = threading.Event()
    try:
        response = handle(cancel)
    except Busy:
        response = encode({"v": CONTRACT["v"], "ok": False, "error": "busy"})
    except Exception:
        # Never return URLs, command lines, paths or exception text on failure.
        response = encode({"v": CONTRACT["v"], "ok": False, "error": "unavailable"})
    if cancel.is_set():
        return 1
    sys.stdout.buffer.write(response)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(1)
