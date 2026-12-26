"""Optional offline search of a fixed Python 3.14 documentation collection.

Only the operator's build command accesses the network. The live server
keeps public passages and their word postings in RAM, with no query cache.
"""

import collections
import hashlib
import json
import math
import os
import re
import socket
import stat
import time
from pathlib import Path

SOCKET = Path("/run/jarvis-doc-index/index.sock")
VERSION = "3.14"
HOST = "docs.python.org"
MODULES = tuple(
    """
    argparse asyncio-task bisect calendar collections concurrent.futures configparser
    contextlib copy csv dataclasses datetime decimal enum fnmatch functools glob
    gzip heapq io itertools json logging math operator os os.path pathlib pprint
    queue random re shutil sqlite3 statistics string subprocess sys tempfile
    textwrap threading time tomllib typing unittest urllib.parse uuid zipfile zoneinfo
""".split()
)
LIMIT = 1_500_000
MAX_SNAPSHOT = 16 * 1024 * 1024
LIFETIME = 30 * 86400
MAX_QUERY = 768
MAX_REPLY = 32768
MAX_EXCERPT = 2200
_WORD = re.compile(r"[a-z][a-z0-9_]*")
_MODULE = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*")
_DOCS = re.compile(r"\b(?:documentation|docs?|reference|manual|stdlib|standard library)\b")
_LIVE = re.compile(
    r"(?:(?:https?:|www\.|@|/)|\b(?:latest|newest|recent|today|current|news|changed|"
    r"compare|compared|cross.check|verify|versus|vs|alternatives|github|reddit|stackoverflow|pypi|third.party|"
    r"vulnerability|security|cve|release|changelog|benchmarks?|migration|tutorials?|20[0-9]{2})\b)"
)
_IGNORE = frozenset(
    """
    python documentation docs doc reference manual library standard stdlib for me please
    how why what show does use using function method class module explain example find
    from return returns is it be how can should do when and the with that this are its
    where which help look up describe arguments parameters according official
    about get on in of to at a an as or by if does each can you tell give examples
    behavior details call means mean usage definition page pages built std lib read
""".split()
)


def url(module):
    if module not in MODULES:
        raise ValueError("Unknown manual.")
    return f"https://{HOST}/{VERSION}/library/{module}.html"


def _title(module):
    return f"Python {VERSION} documentation — {module}"


def _scope(query):
    if (
        type(query) is not str
        or not 1 <= len(query) <= MAX_QUERY
        or not query.isprintable()
        or not query.isascii()
    ):
        return []
    text = query.lower()
    if _LIVE.search(text) or not _DOCS.search(text) or "python" not in _WORD.findall(text):
        return []
    if any(
        v not in ("3", VERSION)
        for v in re.findall(r"\b(?:python\s*)?v?(\d+(?:\.\d+)+|[23])\b", text)
    ):
        return []
    found = []
    for word in _MODULE.findall(text):
        root = word.partition(".")[0]
        if root == "asyncio":
            root = "asyncio-task"
        elif word == "os.path" or word.startswith("os.path."):
            root = "os.path"
        elif root in {"concurrent", "urllib"}:
            root = {"concurrent": "concurrent.futures", "urllib": "urllib.parse"}[root]
            if word != root and not word.startswith(root + "."):
                return []
        if root in MODULES and root not in found:
            found.append(root)
    return found if len(found) <= 3 else []


def eligible(query):
    """Use the normal public search for anything outside this collection."""
    return bool(_scope(query))


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()


def _text(s, cap):
    return (
        type(s) is str
        and 1 <= len(s) <= cap
        and s.isprintable()
        and bool(s.strip())
        and "<" not in s
        and ">" not in s
    )


def _extract(raw):
    from html.parser import HTMLParser

    class Reader(HTMLParser):
        def __init__(self):
            super().__init__()
            self.level = 0
            self.skip = 0
            self.block = ""
            self.buf = []
            self.section = ""
            self.lines = []
            self.chunks = []

        def handle_starttag(self, tag, attrs):
            if not self.level:
                if tag == "div" and ("role", "main") in attrs:
                    self.level = 1
                return
            if tag == "div":
                self.level += 1
            if tag in {"pre", "script", "style", "nav", "svg", "template", "noscript"}:
                self.skip += 1
            if self.skip:
                return
            if tag in {"h1", "h2", "h3", "h4", "dt", "p"}:
                self.block = tag
                self.buf = []

        def handle_endtag(self, tag):
            if not self.level:
                return
            if tag == "div":
                self.level -= 1
            if tag in {"pre", "script", "style", "nav", "svg", "template", "noscript"}:
                self.skip = max(0, self.skip - 1)
            if self.skip or tag != self.block:
                return
            self.block = ""
            s = "".join(self.buf).replace("¶", "").replace("<", "‹").replace(">", "›")
            s = " ".join("".join(c if c.isprintable() else " " for c in s).split())
            if not s or s.startswith("Source code:"):
                return
            if tag != "p":
                self.finish()
                self.section = s[:360]
                return
            if self.lines and sum(map(len, self.lines)) + len(s) > 850:
                self.finish()
            while len(s) > 1000:
                end = s.rfind(" ", 600, 1001)
                end = end if end > 0 else 1000
                self.lines.append(s[:end])
                self.finish()
                s = s[end:].lstrip()
            if s:
                self.lines.append(s)

        def handle_data(self, data):
            if self.level and self.block and not self.skip:
                self.buf.append(data)

        def finish(self):
            if self.section and self.lines:
                self.chunks.append([self.section, " ".join(self.lines)])
            self.lines = []

    reader = Reader()
    reader.feed(raw.decode("utf-8"))
    reader.close()
    reader.finish()
    return reader.chunks


def _download(module):
    import http.client

    target = url(module).removeprefix(f"https://{HOST}")
    connection = http.client.HTTPSConnection(HOST, timeout=8)
    try:
        connection.request(
            "GET", target, headers={"Accept": "text/html", "Accept-Encoding": "identity"}
        )
        response = connection.getresponse()
        if (
            response.status != 200
            or response.headers.get_content_type() != "text/html"
            or response.getheader("Content-Encoding", "identity") != "identity"
            or response.getheader("Content-Disposition") is not None
            or (response.length is not None and response.length > LIMIT)
        ):
            raise ValueError(f"Invalid documentation response for {module}.")
        raw = response.read(LIMIT + 1)
        if len(raw) > LIMIT or b"\0" in raw or b"Python 3.14." not in raw:
            raise ValueError(f"Invalid documentation for {module}.")
        return _extract(raw)
    finally:
        connection.close()


def _validate(data):
    if type(data) is not dict or data.keys() != {"version", "created", "manuals"}:
        raise ValueError("Invalid snapshot.")
    if data["version"] != VERSION or type(data["created"]) is not int:
        raise ValueError("Unexpected documentation version.")
    if not -300 <= time.time() - data["created"] < LIFETIME:
        raise ValueError("Rebuild the documentation snapshot.")
    manuals = data["manuals"]
    if type(manuals) is not dict or manuals.keys() != set(MODULES):
        raise ValueError("Unexpected manual selection.")
    for name, rows in manuals.items():
        if (
            type(rows) is not list
            or not 3 <= len(rows) <= 2000
            or not all(
                type(row) is list and len(row) == 2 and _text(row[0], 360) and _text(row[1], 1000)
                for row in rows
            )
        ):
            raise ValueError(f"Invalid manual {name}.")
    return data


def _build(path):
    from concurrent.futures import ThreadPoolExecutor
    from tempfile import NamedTemporaryFile

    with ThreadPoolExecutor(max_workers=3) as pool:
        manuals = dict(zip(MODULES, pool.map(_download, MODULES)))
    data = _validate({"version": VERSION, "created": int(time.time()), "manuals": manuals})
    raw = _encoded(data)
    output = hashlib.sha256(raw).hexdigest().encode() + b"\n" + raw
    if len(output) > MAX_SNAPSHOT:
        raise ValueError("Snapshot is too large.")
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(output)
            f.flush()
            os.fsync(f.fileno())
            os.link(tmp, path)  # Never overwrite an existing snapshot or symlink.
        finally:
            tmp.unlink(missing_ok=True)
    return data


def _load(path):
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_mode & 0o022
        or info.st_uid not in {os.getuid(), 0}
        or info.st_size > MAX_SNAPSHOT
    ):
        raise ValueError("Invalid snapshot file.")
    with path.open("rb") as f:
        raw = f.read(MAX_SNAPSHOT + 1)
    digest, sep, body = raw.partition(b"\n")
    if not sep or len(raw) > MAX_SNAPSHOT or hashlib.sha256(body).hexdigest().encode() != digest:
        raise ValueError("Snapshot checksum failed.")
    return _validate(json.loads(body.decode("utf-8")))


def _words(text):
    return {w for w in _WORD.findall(text.lower()) if len(w) >= 2 and w not in _IGNORE}


class Index:
    """Inverted index of trusted public text only, built once per process."""

    def __init__(self, data):
        self.created = _validate(data)["created"]
        self.manuals = data["manuals"]
        self.postings = {}
        for module, rows in self.manuals.items():
            postings = collections.defaultdict(list)
            for i, (heading, body) in enumerate(rows):
                symbol = _words(heading.partition("(")[0])
                title = _words(heading)
                for token in title | _words(body):
                    weight = 7 if token in symbol else 3 if token in title else 1
                    postings[token].append((i, weight))
            self.postings[module] = dict(postings)

    def _rank(self, module, terms):
        rows = self.manuals[module]
        scores = collections.Counter()
        positions = self.postings[module]
        for term in sorted(terms):
            matches = positions.get(term, ())
            scale = 1 + math.log((len(rows) + 1) / (len(matches) + 1))
            for i, weight in matches:
                scores[i] += weight * scale
        if not scores and terms:
            return ""
        selected = sorted(scores, key=lambda i: (-scores[i], i))[:3] if scores else [0, 1]
        parts = []
        for i in selected:
            heading, body = rows[i]
            if heading.endswith(":"):
                for parent, _ in reversed(rows[:i]):
                    if not parent.endswith(":"):
                        heading = parent.partition("(")[0] + " " + heading
                        break
            parts.append(heading + " — " + body)
        value = " … ".join(parts)
        return value[: MAX_EXCERPT - 1] + "…" if len(value) > MAX_EXCERPT else value

    def search(self, query):
        modules = _scope(query)
        if not modules or not -300 <= time.time() - self.created < LIFETIME:
            return []
        terms = _words(query) - _words(" ".join(modules))
        # Unknown subjects, invented methods and unsupported comparisons belong
        # on the live route. A single word such as "time" can name a module.
        if any(not any(term in self.postings[m] for m in modules) for term in terms):
            return []
        hits = []
        for module in modules:
            excerpt = self._rank(module, terms)
            if not excerpt:
                return []
            hits.append(
                {"title": _title(module), "url": url(module), "read": True, "excerpt": excerpt}
            )
        return hits


def _receive(conn, limit, end):
    buf = bytearray()
    while True:
        conn.settimeout(max(end - time.monotonic(), 0))
        part = conn.recv(min(limit + 1 - len(buf), 8192))
        if not part:
            return bytes(buf)
        buf.extend(part)
        if len(buf) > limit:
            raise ValueError("Too much data.")


def _exchange(conn, index):
    end = time.monotonic() + 0.25
    query = _receive(conn, 4 * MAX_QUERY, end).decode("utf-8")
    hits = index.search(query)
    output = _encoded(hits)
    conn.settimeout(max(end - time.monotonic(), 0))
    conn.sendall(output if len(output) <= MAX_REPLY else b"[]")


def serve(index, path=SOCKET):
    """Serve only on a private local socket. The service user owns the directory."""
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o027:
        raise ValueError("Invalid runtime directory.")
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
        try:
            path.chmod(0o660)
            server.listen(4)
            while True:
                conn, _ = server.accept()
                with conn:
                    try:
                        _exchange(conn, index)
                    except (OSError, ValueError):
                        pass  # Drop stalled and malformed requests without logging the query.
        finally:
            path.unlink(missing_ok=True)


def lookup(query, path=SOCKET):
    """Return validated rows or [] on any miss, including a busy server."""
    modules = _scope(query)
    if not modules:
        return []
    end = time.monotonic() + 0.25
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(0.25)
            client.connect(str(path))
            client.settimeout(max(end - time.monotonic(), 0))
            client.sendall(query.encode())
            client.shutdown(socket.SHUT_WR)
            rows = json.loads(_receive(client, MAX_REPLY, end).decode("utf-8"))
        if type(rows) is not list or len(rows) != len(modules):
            return []
        for row, module in zip(rows, modules):
            if (
                type(row) is not dict
                or row.keys() != {"title", "url", "read", "excerpt"}
                or row["url"] != url(module)
                or row["title"] != _title(module)
                or row["read"] is not True
                or not _text(row["excerpt"], MAX_EXCERPT)
            ):
                return []
        return rows
    except (OSError, ValueError, RecursionError):
        return []


def _bench(index):
    import resource
    import statistics

    checks = """
        pathlib Path.read_text|read_text|decoded
        pathlib Path.mkdir|mkdir|directory
        json.dumps|dumps|serialize
        json.loads|loads|deserialize
        math.isclose|isclose|tolerance
        zipfile.ZipFile|zipfile|archive
        sqlite3.connect|connect|connection
        collections.Counter|counter|counts
        functools.lru_cache|lru_cache|cache
        itertools.chain|chain|iterable
        statistics.median|median|middle
        csv.DictReader|dictreader|dict
        asyncio.gather|gather|concurrently
        concurrent.futures.ThreadPoolExecutor|threadpoolexecutor|threads
        uuid.uuid4|uuid4|random
        logging.basicConfig|basicconfig|root
        re.findall|findall|matches
        os.path.join|join|path
        tempfile.TemporaryDirectory|temporarydirectory|directory
        unittest assertEqual|assertequal|equal
    """.strip().splitlines()
    elapsed = []
    missed = []
    for check in checks:
        subject, name, fact = check.strip().split("|")
        query = f"Python 3.14 documentation for {subject}"
        for _ in range(50):
            start = time.perf_counter()
            rows = index.search(query)
            elapsed.append((time.perf_counter() - start) * 1000)
        text = rows[0]["excerpt"].lower() if rows else ""
        if name not in text or fact not in text:
            missed.append(subject)
    return {
        "lookups": len(elapsed),
        "checks": len(checks),
        "missed": missed,
        "median_ms": round(statistics.median(elapsed), 4),
        "p95_ms": round(sorted(elapsed)[int(len(elapsed) * 0.95)], 4),
        "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    }


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("build", "serve", "check", "bench"))
    parser.add_argument("snapshot", type=Path)
    opts = parser.parse_args()
    os.umask(0o077)
    data = _build(opts.snapshot) if opts.command == "build" else _load(opts.snapshot)
    if opts.command == "serve":
        serve(Index(data))
        return
    result = {
        "manuals": len(data["manuals"]),
        "passages": sum(map(len, data["manuals"].values())),
        "version": data["version"],
        "created": data["created"],
    }
    if opts.command == "bench":
        result.update(_bench(Index(data)))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
