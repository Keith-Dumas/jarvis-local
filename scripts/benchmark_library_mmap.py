"""Compare read-only SQLite memory mapping on the existing library workloads.

Linux only. No application launch, OS cache eviction or record output. Each
sample runs in a short-lived process to include both uncached views and their
cached repeats. The OS page cache is shared as it would be during normal use.
"""

import argparse
import importlib.util
import json
import resource
import sqlite3
import statistics
import subprocess
import sys
from pathlib import Path

from jarvis.config import Settings

MIB = 1 << 20
REQUESTS = (None, 256, 512, 1024, 2048, 4096)


def _workloads():
    spec = importlib.util.spec_from_file_location(
        "library_benchmarks", Path(__file__).with_name("benchmark_library_queries.py")
    )
    suite = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(suite)
    return suite


def _sample(database, request, repeats):
    from unittest.mock import patch

    suite = _workloads()
    original = sqlite3.connect
    expected = database.absolute().as_uri() + "?mode=ro"
    effective = None

    def connect(path, *args, **kwargs):
        # Include the separate memoized views in jarvis.read_snapshot.
        nonlocal effective
        if path != expected or kwargs.get("uri") is not True:
            raise RuntimeError("Only the selected read-only database may be opened.")
        connection = original(path, *args, **kwargs)
        try:
            connection.execute("PRAGMA query_only=ON")
            if request is not None:
                size = connection.execute(f"PRAGMA mmap_size={request * MIB}").fetchone()[0]
            elif effective is None:
                size = connection.execute("PRAGMA mmap_size").fetchone()[0]
            else:
                size = effective
            if effective is not None and size != effective:
                raise RuntimeError("Inconsistent SQLite mapping support.")
            effective = size
        except BaseException:
            connection.close()
            raise
        return connection

    with patch.object(sqlite3, "connect", connect):
        report = suite.benchmark(suite.Reader(database), repeats)
    return {
        "request_mib": request,
        "effective_bytes": effective,
        "peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2),
        **report,
    }


def _child(database, index, repeats):
    run = subprocess.run(
        [
            sys.executable,
            "-IB",
            str(Path(__file__).resolve()),
            "--database",
            str(database),
            "--sample",
            str(index),
            "--repeats",
            str(repeats),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=120,
    )
    if run.returncode:
        raise RuntimeError("A sample failed. Use a quiet library and the project environment.")
    return json.loads(run.stdout)


def _report(database, rounds, repeats):
    samples = [[] for _ in REQUESTS]
    counts = set()
    # Rotate starting point and alternate directions to reduce drift bias.
    for i in range(rounds):
        start = i // 2
        order = [(start + k) % len(REQUESTS) for k in range(len(REQUESTS))]
        if i % 2:
            order.reverse()
        for index in order:
            sample = _child(database, index, repeats)
            counts.add(sample["records"])
            samples[index].append(sample)
    if len(counts) != 1:
        raise RuntimeError("Record count changed. Use a quiet library.")
    results = []
    for batch in samples:
        first = batch[0]
        workflows = first["timings"].keys()
        times = {
            name: {
                label: round(statistics.median(r["timings"][name][label] for r in batch), 4)
                for label in ("first_ms", "median_repeat_ms")
            }
            for name in workflows
        }
        results.append(
            {
                "request_mib": first["request_mib"],
                "effective_bytes": first["effective_bytes"],
                "median_peak_rss_mib": statistics.median(r["peak_rss_mib"] for r in batch),
                "first_views_ms": [
                    round(sum(r["timings"][w]["first_ms"] for w in ("authors", "summary")), 3)
                    for r in batch
                ],
                "repeat_sum_ms": [
                    round(sum(t["median_repeat_ms"] for t in r["timings"].values()), 3)
                    for r in batch
                ],
                "workflow_medians": times,
            }
        )
    return {
        "sqlite": sqlite3.sqlite_version,
        "records": counts.pop(),
        "rounds": rounds,
        "repeats": repeats,
        "mappings": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--sample", type=int, choices=range(len(REQUESTS)), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not sys.platform.startswith("linux") or sys.maxsize <= 2**32:
        parser.error("Requires 64-bit Linux.")
    if not (1 <= args.rounds <= 12 and 1 <= args.repeats <= 100):
        parser.error("Use 1–12 rounds and 1–100 repeats.")
    db = args.database or Settings.from_env().database
    if args.sample is not None:
        result = _sample(db, REQUESTS[args.sample], args.repeats)
    else:
        result = _report(db, args.rounds, args.repeats)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
