"""Bounded text checks shared by the local hub and the standalone Python worker.

The fingerprint and zlib byte count cover the original bytes, including a possible
initial UTF-8 BOM. For line statistics that BOM is ignored, CRLF, CR and LF end a
line, and a trailing terminator adds no extra line. Words are whitespace-separated
tokens in the source, including JSON syntax. Duplicates count every repetition of
an exact nonblank line beyond its first appearance. Whitespace and case matter.

JSONL skips blank lines. Malformed JSON, duplicate keys, unpaired surrogates,
nonstandard constants and nesting deeper than 64 containers count as invalid.
Examples count rows with a nonempty prompt/response or adjacent user/assistant
messages, including duplicates. This checks shape only and grants no permission
to ingest, train or treat a message as the owner's.
"""

import hashlib
import json
import re
import zlib
from codecs import BOM_UTF8

MAX_BYTES = 16 * 1024 * 1024
MAX_LINES = 100_000
MAX_LINE_BYTES = 256 * 1024
_BREAK = re.compile(rb"\r\n?|\n")
_BINARY = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_COUNTS = (
    "bytes",
    "lines",
    "blank_lines",
    "words",
    "duplicate_lines",
    "compressed_bytes",
    "invalid_json",
    "examples",
)
_FIELDS = frozenset(("kind", "sha256", *_COUNTS))
_INVALID = "Invalid document report"


def _kind(kind):
    if type(kind) is not str or kind not in ("text", "jsonl"):
        raise ValueError("Choose text or JSONL")


def _lines(data, kind):
    _kind(kind)
    if type(data) is not bytes or len(data) > MAX_BYTES:
        raise ValueError("Choose a text file up to 16 MiB")
    start = len(BOM_UTF8) if data.startswith(BOM_UTF8) else 0
    count = 0
    # Most exports use LF only. Search them with the bytes fast path.
    mixed = b"\r" in data
    while start < len(data):
        count += 1
        if count > MAX_LINES:
            raise ValueError("Choose a document with at most 100,000 lines")
        if mixed:
            end = _BREAK.search(data, start, start + MAX_LINE_BYTES + 2)
            stop = end.start() if end else len(data)
            following = end.end() if end else stop
        else:
            stop = data.find(b"\n", start, start + MAX_LINE_BYTES + 1)
            if stop < 0:
                stop = len(data)
            following = stop + 1
        if stop - start > MAX_LINE_BYTES:
            raise ValueError("Choose a document with lines up to 256 KiB each")
        raw = data[start:stop]
        try:
            line = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("Choose a UTF-8 text file") from None
        if _BINARY.search(line):
            raise ValueError("Binary data and control characters are unsupported")
        yield raw, line
        start = following


def validate_text(data: bytes, kind: str) -> None:
    """Enforce the same text and size gates on the laptop before a transfer."""
    for _ in _lines(data, kind):
        pass


def _object(pairs):
    row = dict(pairs)
    if len(pairs) != len(row):
        raise ValueError("Duplicate JSON key")
    return row


def _constant(_):
    raise ValueError("Invalid JSON constant")


def _number(_):
    # Never convert large numbers to Python integers or to strings that could
    # pass a text-field check. Only the structure and text fields are needed.
    return None


def _check_json(value, depth=0):
    if depth >= 64 and isinstance(value, (list, dict)):
        raise ValueError("JSON nesting too deep")
    if isinstance(value, dict):
        for key, item in value.items():
            _check_json(key, depth + 1)
            _check_json(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_json(item, depth + 1)
    elif isinstance(value, str) and _SURROGATE.search(value):
        raise ValueError("Invalid Unicode scalar")


def _content(value):
    return isinstance(value, str) and bool(value.strip()) and not _BINARY.search(value)


def _decoder():
    return json.JSONDecoder(
        object_pairs_hook=_object,
        parse_constant=_constant,
        parse_int=_number,
        parse_float=_number,
    )


def _example(decoder, line):
    value = decoder.decode(line)
    _check_json(value)
    if not isinstance(value, dict):
        return False
    if _content(value.get("prompt")) and _content(value.get("response")):
        return True
    messages = value.get("messages")
    if not isinstance(messages, list):
        return False
    user = False
    for entry in messages:
        if not isinstance(entry, dict) or not _content(entry.get("content")):
            user = False
            continue
        if user and entry.get("role") == "assistant":
            return True
        user = entry.get("role") == "user"
    return False


def _compressed_size(data):
    compressor = zlib.compressobj(level=6)
    view = memoryview(data)
    size = 0
    for start in range(0, len(view), 1024**2):
        size += len(compressor.compress(view[start : start + 1024**2]))
    return size + len(compressor.flush())


def _line_counts(data, kind):
    # Store one small classification per digest, never the line or parsed object.
    # Keep invalid rows and repeated examples in the aggregate totals.
    seen = {}
    decoder = _decoder() if kind == "jsonl" else None
    lines = blanks = words = duplicates = invalid = examples = 0
    for raw, line in _lines(data, kind):
        lines += 1
        if not line or line.isspace():
            blanks += 1
            continue
        # split is bounded by the 256 KiB line cap and uses Unicode whitespace.
        words += len(line.split())
        key = hashlib.sha256(raw).digest()
        if key in seen:
            duplicates += 1
            status = seen[key]
        else:
            status = 0
            if decoder is not None:
                try:
                    status = int(_example(decoder, line))
                except (ValueError, RecursionError):
                    status = -1
            seen[key] = status
        if status == 1:
            examples += 1
        elif status == -1:
            invalid += 1
    return dict(
        lines=lines,
        blank_lines=blanks,
        words=words,
        duplicate_lines=duplicates,
        invalid_json=invalid,
        examples=examples,
    )


def _byte_counts(data):
    return dict(sha256=hashlib.sha256(data).hexdigest(), compressed_bytes=_compressed_size(data))


def inspect_text(data: bytes, kind: str) -> dict:
    """Return fixed aggregate fields only, without storing any input on disk."""
    if type(data) is bytes and 1024**2 <= len(data) <= MAX_BYTES:
        # zlib and hashlib release the GIL on large buffers. Share one immutable
        # input with a single short-lived worker instead of copying it to a process.
        from concurrent.futures import ThreadPoolExecutor

        _kind(kind)
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                future = pool.submit(_byte_counts, data)
            except RuntimeError:
                # Restricted accounts may have no spare thread available.
                future = None
            counts = _line_counts(data, kind)
            sizes = future.result() if future is not None else _byte_counts(data)
    else:
        counts = _line_counts(data, kind)
        sizes = _byte_counts(data)
    return dict(kind=kind, bytes=len(data), **sizes, **counts)


def validate_report(value, kind, size, digest) -> dict:
    """Check an untrusted worker report against the approved byte count and digest.

    Matching shape and identity cannot establish the honesty of the remote counts.
    """
    _kind(kind)
    if (
        type(value) is not dict
        or len(value) != len(_FIELDS)
        or any(type(k) is not str for k in value)
        or value.keys() != _FIELDS
        or type(size) is not int
        or not 0 <= size <= MAX_BYTES
        or type(digest) is not str
        or not re.fullmatch("[0-9a-f]{64}", digest)
        or type(value["sha256"]) is not str
        or value["sha256"] != digest
        or type(value["kind"]) is not str
        or value["kind"] != kind
        or any(type(value[k]) is not int or value[k] < 0 for k in _COUNTS)
        or value["bytes"] != size
    ):
        raise ValueError(_INVALID)
    lines = value["lines"]
    blanks = value["blank_lines"]
    nonblank = lines - blanks
    words = value["words"]
    tagged = value["invalid_json"] + value["examples"]
    # zlib compressBound for the default window and memory settings.
    bound = size + (size >> 12) + (size >> 14) + (size >> 25) + 13
    if (
        lines > min(size, MAX_LINES)
        or size > lines * (MAX_LINE_BYTES + 2) + len(BOM_UTF8)
        or (
            not lines
            and size
            and (size != len(BOM_UTF8) or digest != hashlib.sha256(BOM_UTF8).hexdigest())
        )
        or (
            not size
            and (digest != hashlib.sha256(b"").hexdigest() or value["compressed_bytes"] != 8)
        )
        or blanks > lines
        or (not nonblank and words)
        or not nonblank <= words <= (size + 1 - blanks) // 2
        or value["duplicate_lines"] > max(0, nonblank - 1)
        or not 8 + bool(size) <= value["compressed_bytes"] <= bound
        or tagged > nonblank
        or (kind == "text" and tagged)
    ):
        raise ValueError(_INVALID)
    return value.copy()


def _limits():
    """Apply hard Linux ceilings on this subprocess only, never relax a lower cap."""
    import resource

    for key, ceiling in (
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_AS, 384 * 1024**2),
        (resource.RLIMIT_CPU, 20),
    ):
        for current in resource.getrlimit(key):
            if current != resource.RLIM_INFINITY:
                ceiling = min(ceiling, current)
        resource.setrlimit(key, (ceiling, ceiling))


def _main():
    """Single local byte stream in, one bounded report out. No paths or diagnostics."""
    import sys

    try:
        _limits()
        if len(sys.argv) != 2:
            return 2
        kind = sys.argv[1]
        _kind(kind)
        data = sys.stdin.buffer.read(MAX_BYTES + 1)
        result = inspect_text(data, kind)
        sys.stdout.write(json.dumps(result, separators=(",", ":")) + "\n")
        sys.stdout.flush()
    except Exception:
        # Never include decoder details, the request or a traceback on stderr.
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
