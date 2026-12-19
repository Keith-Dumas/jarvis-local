"""Validate an export into a bounded disk spool before indexing any of its records."""

from __future__ import annotations

import json
import time
from dataclasses import fields
from operator import attrgetter
from pathlib import Path

from .importers.archives import members
from .importers.formats import Record, parse_member
from .importers.git_export import GitStager

MAX_IMPORT_RECORDS = 2_000_000
MAX_IMPORT_TEXT = 2 * 1024**3
MAX_BATCH_BYTES = 4 * 1024**2

# The JSONL spool lives only for this import. Use Record's constructor order
# instead of copying nested metadata and repeating the field names on every row.
_record_values = attrgetter(*(field.name for field in fields(Record)))


def stage(original, filename, directory, progress, *, skip_images=False, private=(), reuse=None):
    from .importers.streaming import iter_json_records

    path = directory / "records.jsonl"
    stager = GitStager(directory / "git", skip_images=skip_images)
    ignored_images = 0
    ignored_private = 0
    warnings, errors = [], []
    count, text_bytes, entries = 0, 0, 0
    last_update = 0
    encode = json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).encode
    proof = None
    # A fresh spool must never replace an existing file or follow a link.
    with path.open("xb") as spool:

        def append(record, member):
            nonlocal count, text_bytes
            count += 1
            text_bytes += len(record.content.encode())
            if count > MAX_IMPORT_RECORDS or text_bytes > MAX_IMPORT_TEXT:
                raise OverflowError("Export exceeds 2 million records or 2 GiB of normalized text")
            line = (encode((_record_values(record), member)) + "\n").encode()
            if proof is not None:
                proof.add(record, line)
            spool.write(line)
            update(member)

        def update(member, *, force=False):
            nonlocal last_update
            if force or time.monotonic() - last_update > 2:
                progress(
                    {
                        "phase": "reading",
                        "entries": entries,
                        "records": count,
                        "ignored_images": ignored_images + stager.ignored_images,
                        "ignored_private": ignored_private,
                        "text_bytes": text_bytes,
                        "member": member,
                    }
                )
                last_update = time.monotonic()

        for name, raw, size, digest, warning in members(
            original, filename, stager, directory, skip_images=skip_images, private=private
        ):
            entries += 1
            if digest is None:
                if name.startswith(private):
                    ignored_private += 1
                    update("")
                else:
                    ignored_images += 1
                    update(name)
                continue
            if warning:
                warnings.append({"member": name, "warning": warning})
            if any(p.endswith(".git") for p in name.split("/")):
                continue
            update(name)
            start = spool.tell()
            previous_count, previous_bytes = count, text_bytes
            try:
                if isinstance(raw, Path):
                    if reuse is not None:
                        proof = reuse.proof(name, digest)
                        if reuse.replay(name, proof, append):
                            continue
                        if count != previous_count:
                            # A stale hint must never publish partial rows.
                            spool.seek(start)
                            spool.truncate()
                            count, text_bytes = previous_count, previous_bytes
                            proof = reuse.proof(name, digest)
                    with raw.open("rb") as stream:
                        for record in iter_json_records(stream, filename + "/" + name):
                            append(record, name)
                    if proof is not None:
                        reuse.remember(name, proof, count - previous_count)
                else:
                    for record in parse_member(name, raw, size, digest):
                        append(record, name)
            except (OverflowError, InterruptedError):
                raise
            except Exception as exc:
                # A malformed JSON member contributes no half-parsed records.
                spool.seek(start)
                spool.truncate()
                count, text_bytes = previous_count, previous_bytes
                errors.append({"member": name, "error": str(exc)[:500]})
                if Path(name).suffix.lower() == ".pdf":
                    # Failed text extraction must still leave a selectable retained
                    # PDF for the isolated, page-by-page extraction workflow.
                    for record in parse_member(name, None, size, digest):
                        append(record, name)
            finally:
                proof = None
                if isinstance(raw, Path):
                    raw.unlink(missing_ok=True)
        for record, member in stager.records(warnings):
            append(record, member)
        # Empty or entirely skipped imports have no indexing batch where
        # the service could otherwise observe a pending cancellation.
        update("", force=True)
    return path, {
        "entries": entries,
        "reused_members": reuse.reused if reuse else 0,
        "reused_records": reuse.reused_records if reuse else 0,
        "ignored_images": ignored_images + stager.ignored_images,
        "ignored_private": ignored_private,
        "records": count,
        "text_bytes": text_bytes,
        "warnings": warnings,
        "errors": errors,
    }


def batches(path, size=1000):
    """Bound both row count and encoded bytes, keeping large records indivisible."""
    batch = []
    used = 0
    with path.open("rb") as stream:
        for line in stream:
            if batch and used + len(line) > MAX_BATCH_BYTES:
                yield batch
                batch = []
                used = 0
            used += len(line)
            record, member = json.loads(line.decode("utf-8"))
            batch.append((Record(*record), member))
            del line, record
            if len(batch) >= size or used >= MAX_BATCH_BYTES:
                yield batch
                batch = []
                used = 0
        if batch:
            yield batch
