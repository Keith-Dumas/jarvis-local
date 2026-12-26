"""Benchmark cited chunk generation on synthetic text. No model or database.

Run with PYTHONPATH=src .venv/bin/python -B scripts/benchmark_line_pieces.py
The timed step excludes fixture construction, output comparison, text decoding,
archive processing, indexing, writing mirrors and inference.
"""

import argparse
import hashlib
import json
import re
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from jarvis import ingestion

ORIGINAL_BREAK = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")
CURRENT = ingestion._line_pieces
FIXTURES = {
    "chat_crlf": "2026-11-03T00:01:05.323Z: generic example synthetic assistant message.\r\n",
    "code": "query.connect()\n",
    "unicode": "café 😀\u2028machine learning string 🥎\n",
    "long_lines": "x" * 5000 + "\n",
    "unbroken": "x",
}


def previous(text, max_chars):
    """The original streaming scanner, reproduced for paired comparisons."""
    start = 0
    number = 1
    for match in ORIGINAL_BREAK.finditer(text):
        end = match.start()
        for pos in range(start, max(start + 1, end), max_chars):
            yield number, text[pos : min(pos + max_chars, end)]
        number += 1
        start = match.end()
    for pos in range(start, len(text), max_chars):
        yield number, text[pos : pos + max_chars]


def digest(text, scanner):
    result = hashlib.sha256()
    with patch.object(ingestion, "_line_pieces", scanner):
        for item in ingestion.iter_chunks(text):
            result.update(json.dumps(item, separators=(",", ":")).encode())
    return result.hexdigest()


def measure(text, repeats):
    expected = digest(text, previous)
    if expected != digest(text, CURRENT):
        raise RuntimeError("Changed chunk text or citation")
    timings = {previous: [], CURRENT: []}
    for index in range(repeats):
        order = (CURRENT, previous) if index % 2 else (previous, CURRENT)
        for scanner in order:
            with patch.object(ingestion, "_line_pieces", scanner):
                start = perf_counter_ns()
                count = sum(1 for _ in ingestion.iter_chunks(text))
                timings[scanner].append((perf_counter_ns() - start) / 1e6)
    old, new = median(timings[previous]), median(timings[CURRENT])
    return {
        "characters": len(text),
        "chunks": count,
        "before_ms": round(old, 3),
        "after_ms": round(new, 3),
        "speedup": round(old / new, 2),
        "matching_digest": expected,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=6, choices=range(1, 31))
    args = parser.parse_args()
    for name, sentence in FIXTURES.items():
        text = sentence * ((4 << 20) // len(sentence))
        print(json.dumps({"fixture": name, **measure(text, args.repeats)}), flush=True)


if __name__ == "__main__":
    main()
