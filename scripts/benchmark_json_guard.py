"""Time the JSON guard and Instagram parser on generated data in memory.

Run with PYTHONPATH=src .venv/bin/python -B scripts/benchmark_json_guard.py
The parser measurement includes both passes and normalization. It excludes
archive extraction, database writes and record mirrors.
"""

import argparse
import hashlib
import io
import json
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from jarvis.importers import streaming

CURRENT = streaming._GuardedReader
MEMBER = "instagram.zip/messages/message_1.json"


class PreviousGuard(CURRENT):
    """The previous block check sent every escaped quote to the Python scanner."""

    def _simple_block(self, data):
        if (
            self.trailing_slashes
            or self.string_bytes + len(data) > streaming.MAX_TOKEN_BYTES
            or b'\\"' in data
            or data.count(b'"') > 8192
        ):
            return False
        runs = data.split(b'"')
        if max(map(len, runs[int(self.in_string) :: 2]), default=0) > 128:
            return False
        if len(runs) % 2 == 0:
            self.in_string = not self.in_string
        if self.in_string:
            tail = runs[-1]
            self.string_bytes = len(tail) + (self.string_bytes if len(runs) == 1 else 0)
            self.trailing_slashes = len(tail) - len(tail.rstrip(b"\\"))
        else:
            self.string_bytes = 0
        return True


def fixture(count, quoted):
    messages = [
        {
            "sender_name": "Friend" if i % 2 else "Owner",
            "timestamp_ms": 1700000000000 + i,
            "content": ('hello "world" ' if quoted and i % 12 == 0 else "hello world! ") + str(i),
        }
        for i in range(count)
    ]
    return json.dumps({"title": "Synthetic", "thread_path": "demo", "messages": messages}).encode()


def guard(data):
    reader = streaming._GuardedReader(io.BytesIO(data))
    return sum(map(len, iter(reader.read, b"")))


def parse(data):
    return sum(1 for _ in streaming.iter_json_records(io.BytesIO(data), MEMBER))


def digest(data, reader):
    result = hashlib.sha256()
    with patch.object(streaming, "_GuardedReader", reader):
        for record in streaming.iter_json_records(io.BytesIO(data), MEMBER):
            result.update(repr(record).encode())
            result.update(b"\n")
    return result.hexdigest()


def measure(operation, data, count, rounds):
    timings = {PreviousGuard: [], CURRENT: []}
    for i in range(rounds):
        for reader in reversed(timings) if i % 2 else timings:
            with patch.object(streaming, "_GuardedReader", reader):
                start = perf_counter_ns()
                result = operation(data)
                elapsed = perf_counter_ns() - start
            if result != count:
                raise RuntimeError("Unexpected byte or record count")
            timings[reader].append(elapsed / 1e6)
    previous, current = map(median, timings.values())
    return {
        "previous_ms": round(previous, 3),
        "current_ms": round(current, 3),
        "speedup": round(previous / current, 3),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", default=20_000, type=int)
    parser.add_argument("--rounds", default=6, type=int)
    args = parser.parse_args()
    if args.rows < 1 or args.rounds < 2:
        parser.error("Use at least one row and two rounds")
    report = {"rows": args.rows, "paired_rounds": args.rounds}
    for quoted, name in [(False, "plain"), (True, "quoted_every_twelfth")]:
        data = fixture(args.rows, quoted)
        # Warm both paths and compare all normalized fields outside timed runs.
        before = digest(data, PreviousGuard)
        if before != digest(data, CURRENT):
            raise RuntimeError("Parsed records differ")
        report[name] = {
            "bytes": len(data),
            "matching_digest": before[:16],
            "guard": measure(guard, data, len(data), args.rounds),
            "parse": measure(parse, data, args.rows, args.rounds),
        }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
