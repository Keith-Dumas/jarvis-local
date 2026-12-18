"""Measure a synthetic ZIP scan, retaining all production archive validation.

Each fixture has 64 MiB of arbitrary JPEG-named payloads and one text message.
This measures member reads and hashing after the archive is already on disk.
It excludes whole-file hashing, copying, indexing and model generation.
"""

import argparse
import json
import random
import tempfile
import zipfile
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from jarvis.importers.archives import checked_zip, members

COUNT = 256
SIZE = 256 * 1024
MESSAGE = b"Synthetic text message."


def validate(path):
    with checked_zip(path) as archive:
        return len(archive.infolist())


def opened_by(scan):
    """Count actual member opens during warm-up, outside timed trials."""
    opened = []
    original = zipfile.ZipFile.open

    def track(archive, member, *args, **kwargs):
        opened.append(getattr(member, "filename", member))
        return original(archive, member, *args, **kwargs)

    with patch.object(zipfile.ZipFile, "open", track):
        result = scan()
    return result, opened


def benchmark(repeats):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "synthetic.zip"
        payload = random.Random(42).randbytes(SIZE)
        # Generic photo names exercise both policies on exactly the same input.
        # Instagram thread photos are always protected, including on retries.
        names = [f"photos/{i:05d}.jpg" for i in range(COUNT)]
        with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            for name in names:
                archive.writestr(name, payload)
            archive.writestr("message.txt", MESSAGE)

        scans = {
            "read_all": lambda: list(members(path, path.name, skip_images=False)),
            "skip_images": lambda: list(members(path, path.name, skip_images=True)),
            "validation_only": lambda: validate(path),
        }
        full, all_opens = opened_by(scans["read_all"])
        skipped, kept_opens = opened_by(scans["skip_images"])
        total, validation_opens = opened_by(scans["validation_only"])
        if (
            total != len(names) + 1
            or validation_opens
            or all_opens != [*names, "message.txt"]
            or kept_opens != ["message.txt"]
            or len(skipped) != len(full)
            or full[-1] != skipped[-1]
            or full[-1][1] != MESSAGE
            or any(item[3] is None for item in full)
            or any(item[3] is not None for item in skipped[:-1])
        ):
            raise RuntimeError("Unexpected ZIP member access, digest or retained text")

        timings = {name: [] for name in scans}
        order = list(scans)
        for _ in range(repeats):
            for name in order:
                start = perf_counter_ns()
                scans[name]()
                timings[name].append(perf_counter_ns() - start)
            order = order[1:] + order[:1]
        ns = {name: median(samples) for name, samples in timings.items()}

    return {
        "warm_repeats": repeats,
        "synthetic_payload_mib": COUNT * SIZE / 2**20,
        "photo_opens_before": len(all_opens) - 1,
        "photo_opens_after": len(kept_opens) - 1,
        "text_preserved": True,
        "median_ms": {name: round(value / 1e6, 4) for name, value in ns.items()},
        "speedup": round(ns["read_all"] / ns["skip_images"], 2),
        "target_100000x_us": round(ns["read_all"] / 100_000 / 1000, 4),
        "speedup_if_only_current_validation_remained": round(
            ns["read_all"] / ns["validation_only"], 2
        ),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=15)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 100:
        parser.error("Choose 1 to 100 repeats")
    print(json.dumps(benchmark(args.repeats), indent=2))
