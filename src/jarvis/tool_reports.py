"""Small fixed reports for personal chat. No queries, paths or labels from a model."""

from __future__ import annotations

import sqlite3
from time import monotonic

from . import compute_metrics
from .database import utc_now

_IMPORT_STATES = ("complete", "partial", "error", "interrupted", "importing")


def library_status(db, cancel=None):
    """Count records in one snapshot without traversing the inbox or reading content."""
    deadline = monotonic() + 2

    def stop():
        return monotonic() >= deadline or bool(cancel and cancel.is_set())

    try:
        with db.connect() as cx:
            cx.execute("PRAGMA busy_timeout=350")
            cx.execute("PRAGMA query_only=ON")
            cx.set_progress_handler(stop, 1500)
            cx.execute("BEGIN")
            states = dict.fromkeys((*_IMPORT_STATES, "other"), 0)
            for row in cx.execute("SELECT status,count(*) FROM imports GROUP BY status"):
                states[row[0] if row[0] in states else "other"] += row[1]
            totals = cx.execute(
                """SELECT (SELECT count(*) FROM import_records),
                   (SELECT count(*) FROM memories),
                   (SELECT count(*) FROM effective_memory_proposals WHERE status='pending')"""
            ).fetchone()
            if stop():
                raise ValueError("Library count cancelled or timed out.")
    except sqlite3.Error:
        raise ValueError(
            "Library counts are unavailable. Try again when the library is idle."
        ) from None
    return {
        "as_of": utc_now(),
        "imports_by_status": states,
        "indexed_records_including_metadata": totals[0],
        "saved_memories": totals[1],
        "pending_memory_proposals": totals[2],
    }


def runtime_resources():
    """Reuse the bounded sampler. Send only measurements, never names or serial numbers."""
    data = compute_metrics.normalize(compute_metrics.snapshot())
    result = {
        k: data[k] for k in ("threads", "cpu_pct", "cpu_c", "ram_total_mib", "ram_available_mib")
    }
    fields = ("gpu_pct", "gpu_c", "vram_total_mib", "vram_used_mib", "vram_free_mib")
    result["gpus"] = [{k: g.get(k) for k in fields} for g in data["gpus"]]
    return dict(as_of=utc_now(), **result)
