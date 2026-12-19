"""Compare two existing export snapshots without opening their archives."""

from __future__ import annotations

import hashlib
import itertools
import operator
import sqlite3
import threading
import time
from collections import Counter

from .archive_privacy import visible_origins_sql
from .evidence import identifier

# Both arms walk the covering origins key in record order. SQLite merges the
# streams without a temporary sort of potentially millions of message IDs.
# Carry the exact edit identity through that same indexed lookup. This avoids
# a second database query per ChatGPT record, including repeated versions.
_QUERY = """
    WITH origins AS (
        SELECT record_id, 1 AS side FROM record_origins WHERE import_id=?
        UNION ALL
        SELECT record_id, 2 FROM record_origins WHERE import_id=?
    )
    SELECT o.record_id,o.side,r.platform,r.thread_id,substr(r.title,1,160),
           CASE WHEN r.platform='chatgpt' AND r.native_id<>''
                THEN json_array(r.thread_id,r.native_id,r.author,r.role) END
    FROM origins o CROSS JOIN import_records r ON r.id=o.record_id
    WHERE r.kind='message' AND r.platform IN ('instagram','meta','chatgpt')
      AND coalesce(json_extract(r.metadata,'$.withdrawn'),0)=0
      AND coalesce(json_extract(r.metadata,'$.active_branch'),1)!=0
      AND {visible}
    ORDER BY o.record_id
"""
_MAX_THREADS = 20_000
_MAX_EDIT_KEYS = 50_000
_MAX_RESULTS = 50
_LOCK = threading.Lock()


def _count_edits(connection, candidates):
    """Check text differences in bounded batches, keeping message bodies in SQLite."""
    pairs = (pair for pair in candidates if pair and all(pair[1]))
    count = 0
    while batch := list(itertools.islice(pairs, 128)):
        # Parameterize every ID and use the batch index to recover its thread.
        values = ",".join(["(?,?,?)"] * len(batch))
        params = [value for index, (_, ids) in enumerate(batch) for value in (index, *ids)]
        query = f"""
            WITH pairs(idx,current_id,prior_id) AS (VALUES {values})
            SELECT p.idx FROM pairs p
            CROSS JOIN import_records a ON a.id=p.current_id
            CROSS JOIN import_records b ON b.id=p.prior_id
            WHERE a.content<>b.content
        """
        for (index,) in connection.execute(query, params):
            entry, _ = batch[index]
            entry["possible_edits"] += 1
            count += 1
    return count


def _compare(c, current, previous):
    imports = c.execute(
        "SELECT status FROM imports WHERE id IN (?,?)", (current, previous)
    ).fetchall()
    if len(imports) != 2 or any(r[0] not in {"complete", "partial"} for r in imports):
        raise ValueError("Choose two different finished imports")
    # A deduplicated record may carry a title from an excluded source,
    # including one outside this pair. Match the other derived views.
    query = _QUERY.format(visible=visible_origins_sql(c))
    threads = {}
    edit_keys = {}
    limited = False
    counts = Counter(new=0, repeated=0, previous_only=0, possible_edits=0)
    # Count a version once, even if one archive lists it at multiple locators.
    rows = c.execute(query, (current, previous))
    for record_id, group in itertools.groupby(rows, operator.itemgetter(0)):
        _, side, platform, thread, title, edit_key = next(group)
        both = any(row[1] != side for row in group)
        field = "repeated" if both else ("new" if side == 1 else "previous_only")
        key = (platform, thread if len(thread) < 256 else hashlib.sha256(thread.encode()).digest())
        if key not in threads:
            if len(threads) >= _MAX_THREADS:
                raise ValueError("Comparison exceeds the 20,000 conversation limit")
            threads[key] = dict(
                platform=platform, title=title, new=0, repeated=0, previous_only=0, possible_edits=0
            )
        entry = threads[key]
        if field == "new" or "record_id" not in entry:
            entry.update(record_id=record_id, title=title)
        entry[field] += 1
        counts[field] += 1
        # Meta IDs may be generated from the text. Only match unambiguous
        # ChatGPT versions with the same thread, message ID, speaker and role.
        if edit_key is None:
            continue
        identity = hashlib.sha256(edit_key.encode()).digest()
        if identity not in edit_keys:
            if len(edit_keys) >= _MAX_EDIT_KEYS:
                limited = True
                continue
            edit_keys[identity] = (entry, [None, None])
        pair = edit_keys[identity]
        if pair is None:
            continue
        if both or pair[1][side - 1] is not None:
            # A third version or a repeated sighting of the same ID makes
            # attribution ambiguous, even when the first two records differ.
            edit_keys[identity] = None
        else:
            pair[1][side - 1] = record_id

    counts["possible_edits"] = _count_edits(c, edit_keys.values())

    states = Counter(new=0, changed=0, unchanged=0, previous_only=0)
    for entry in threads.values():
        if not entry["new"] and not entry["previous_only"]:
            state = "unchanged"
        elif entry["repeated"] or (entry["new"] and entry["previous_only"]):
            state = "changed"
        else:
            state = "new" if entry["new"] else "previous_only"
        states[state] += 1
        entry["state"] = state
    ordered = sorted(
        threads.values(), key=lambda r: (-r["new"], -r["previous_only"], -r["repeated"], r["title"])
    )
    return {
        "messages": dict(counts),
        "conversations": dict(states),
        "threads": ordered[:_MAX_RESULTS],
        "omitted": max(0, len(threads) - _MAX_RESULTS),
        "partial": any(r[0] == "partial" for r in imports),
        "edits_limited": limited,
    }


def compare_imports(database, current, previous):
    identifier(current, "Current import")
    identifier(previous, "Comparison import")
    if not _LOCK.acquire(blocking=False):
        raise ValueError("A comparison is already running. Try again shortly.")
    try:
        with database.connect() as c:
            c.execute("BEGIN")
            deadline = time.monotonic() + 90
            c.set_progress_handler(lambda: int(time.monotonic() >= deadline), 10000)
            return _compare(c, current, previous)
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
            raise ValueError(
                "Comparison exceeded 90 seconds. Try again when the library is idle."
            ) from None
        raise
    finally:
        _LOCK.release()
