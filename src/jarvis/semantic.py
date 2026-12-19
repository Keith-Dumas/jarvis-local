"""Exact cosine search with bounded RAM, using compact vectors and a top-k heap."""

import heapq
import json
import math
import struct
from copy import copy
from operator import mul
from time import monotonic

from .archive_privacy import visible_origins_sql
from .knowledge import FIELDS, JOINS, filters_sql
from .ollama import OllamaClient, OllamaError
from .search_query import SearchLimit


def cosine_similarity(left, right, *, left_squared=None):
    if len(left) != len(right) or not left:
        return -1.0
    if left_squared is None:
        left_squared = sum(map(mul, left, left))
    norm = math.sqrt(left_squared * sum(map(mul, right, right)))
    return sum(map(mul, left, right)) / norm if norm else -1.0


# Rows created by workspace ingestion or an older CLI can still have JSON
# vectors. Model identity is significant in both the old and compact stores.
MISSING_VECTOR = """
    (c.embedding IS NULL OR c.embedding_model IS NOT ?)
    AND NOT EXISTS (SELECT 1 FROM semantic_vectors v WHERE v.chunk_id=c.id AND v.model=?)
"""
_CURRENT, _ = filters_sql()


def _embedding_joins(connection, filters, fts):
    # For a very small sender/thread, probing its existing index then sorting
    # is cheaper than walking an entire library. For a large one SQLite would
    # sort the same remaining millions of rows before *every* small batch.
    if not filters or not filters.get("platform") or fts:
        return JOINS
    selected, args = "platform=?", [filters["platform"]]
    index = "import_records_author"
    if filters.get("thread_id"):
        selected += " AND thread_id=?"
        args.append(filters["thread_id"])
        index = "records_thread_time"
    elif filters.get("author"):
        selected += " AND author=?"
        args.append(filters["author"])
    if not connection.execute(
        f"SELECT 1 FROM import_records INDEXED BY {index} WHERE {selected} LIMIT 1 OFFSET 512",
        args,
    ).fetchone():
        return JOINS
    # A platform filter already excludes workspace chunks.
    return (
        " FROM chunks c CROSS JOIN import_records r INDEXED BY import_records_document "
        "ON r.document_id=c.document_id "
    )


def pending_embeddings(db, model, after, limit, *, scope=None, imports_only=False):
    """Read one bounded page. Never send hidden evidence to the provider."""
    scope = scope or {}
    where, args = filters_sql(scope.get("filters"))
    if imports_only:
        where += " AND r.id IS NOT NULL"
    fts = db._fts_query(scope.get("query", ""))
    if fts:
        where += " AND c.id IN (SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?)"
        args.append(fts)
    with db.connect() as connection:
        where += " AND " + visible_origins_sql(connection)
        joins = _embedding_joins(connection, scope.get("filters"), fts)
        return [
            dict(row)
            for row in connection.execute(
                "SELECT c.id,c.text"
                + joins
                + " WHERE c.id>? AND "
                + MISSING_VECTOR
                + " AND "
                + where
                + " ORDER BY c.id LIMIT ?",
                [after, model, model, *args, limit],
            )
        ]


def store_embeddings(db, model, rows, vectors, checkpoint=None, *, require_running=False):
    """Store an atomic batch; guarded worker calls return False if the job stopped."""
    if require_running and checkpoint is None:
        raise ValueError("A running-job guard requires a checkpoint")
    if len(rows) != len(vectors):
        raise ValueError("Embedding count mismatch")
    values = []
    dimensions = None
    for row, vector in zip(rows, vectors):
        if (
            not isinstance(vector, (list, tuple))
            or not vector
            or len(vector) > 16384
            or not all(
                type(v) in {int, float} and math.isfinite(v) and abs(v) <= 3.4028234e38
                for v in vector
            )
        ):
            raise ValueError("Invalid embedding")
        if dimensions is not None and dimensions != len(vector):
            raise ValueError("Inconsistent embedding dimensions")
        dimensions = len(vector)
        values.append(
            (
                row["id"],
                model,
                len(vector),
                struct.pack("<" + "f" * len(vector), *vector),
                row["text"],
            )
        )
    with db.connect() as c:
        if require_running:
            # Serialize publication with pause/cancel. An event check alone leaves
            # a window before this transaction acquires its write lock.
            c.execute("BEGIN IMMEDIATE")
            job = c.execute(
                "SELECT status FROM background_jobs WHERE id=?", (checkpoint[0],)
            ).fetchone()
            if job is None or job[0] != "running":
                return False
        if not c.in_transaction:
            c.execute("BEGIN IMMEDIATE")
        eligible = _CURRENT + " AND " + visible_origins_sql(c)
        stored = 0
        for chunk, name, dim, blob, text in values:
            # Source visibility can change while the model is working.
            stored += c.execute(
                "INSERT OR REPLACE INTO semantic_vectors SELECT c.id,?,?,?"
                + JOINS
                + " WHERE c.id=? AND c.text=? AND "
                + eligible,
                (name, dim, blob, chunk, text),
            ).rowcount
        if checkpoint:
            job_id, progress = checkpoint
            if require_running and stored != len(values):
                progress["completed"] -= len(values) - stored
                progress["limit_reached"] = False
            c.execute(
                "UPDATE background_jobs SET progress=? WHERE id=?", (json.dumps(progress), job_id)
            )
    return stored


def search(db, provider, model, query, limit, filters=None, *, deadline=None):
    where, args = filters_sql(filters)
    indexed_scope = filters and (
        filters.get("project_id")
        or filters.get("platform")
        and (filters.get("author") or filters.get("thread_id"))
    )
    fields = "SELECT c.id,v.vector,v.dimensions,c.embedding"
    vector_join = " LEFT JOIN semantic_vectors v ON v.chunk_id=c.id AND v.model=? WHERE "
    with db.connect() as c:
        c.execute("PRAGMA cache_size=-8192")
        if not c.in_transaction:
            c.execute("PRAGMA temp_store=FILE")
        if indexed_scope:
            has_vectors = c.execute(
                "SELECT EXISTS (SELECT 1 FROM semantic_vectors WHERE model=?) OR "
                "EXISTS (SELECT 1 FROM chunks WHERE embedding_model=? AND embedding IS NOT NULL)",
                (model, model),
            ).fetchone()[0]
            if not has_vectors:
                return []
            # Find matching records first and test vector presence per chunk. This
            # avoids materializing every embedding for a small project or thread.
            cursor = c.execute(
                fields
                + JOINS
                + vector_join
                + where
                + " AND (v.chunk_id IS NOT NULL OR (c.embedding_model=? AND c.embedding IS NOT NULL))",
                [model, *args, model],
            )
        else:
            # Start with actual vectors, even if the planner favors a broad record filter.
            cursor = c.execute(
                "WITH candidates(chunk_id) AS (SELECT chunk_id FROM semantic_vectors WHERE model=? "
                "UNION SELECT id FROM chunks WHERE embedding_model=? AND embedding IS NOT NULL) "
                + fields
                + " FROM candidates CROSS JOIN chunks c ON c.id=candidates.chunk_id "
                "JOIN documents d ON d.id=c.document_id "
                "LEFT JOIN import_records r ON r.document_id=d.id " + vector_join + where,
                [model, model, model, *args],
            )
        first = cursor.fetchone()
        if first is None:
            return []
        if deadline is not None and isinstance(provider, OllamaClient):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise SearchLimit()
            # Search must not inherit a multi-minute generation timeout or
            # mutate the provider shared by chat and background indexing.
            provider = copy(provider)
            provider.timeout = min(remaining, provider.timeout)
        try:
            vector = provider.embed(model, [query])[0]
        except OllamaError as exc:
            if deadline is not None and monotonic() >= deadline:
                raise SearchLimit() from exc
            raise
        if not vector or len(vector) > 16384:
            return []
        # Compute the query norm and compile its vector format only once. A
        # stale row's dimensions must never control an allocation or format.
        squared = sum(map(mul, vector, vector))
        if not squared:
            return []
        decoder = struct.Struct(f"<{len(vector)}f")
        best = []

        def consider(row):
            if deadline is not None and monotonic() >= deadline:
                raise SearchLimit()
            try:
                if row["vector"] is not None:
                    if row["dimensions"] != len(vector):
                        return
                    other = decoder.unpack(row["vector"])
                else:
                    other = json.loads(row["embedding"])
                    if not isinstance(other, list):
                        return
                score = cosine_similarity(vector, other, left_squared=squared)
                if math.isfinite(score) and score >= 0.35:
                    heapq.heappush(best, (score, row["id"]))
                    if len(best) > limit:
                        heapq.heappop(best)
            except (ValueError, TypeError, OverflowError, struct.error):
                pass

        consider(first)
        for row in cursor:
            consider(row)
        results = []
        for score, chunk_id in sorted(best, reverse=True):
            item = dict(
                c.execute("SELECT " + FIELDS + JOINS + " WHERE c.id=?", (chunk_id,)).fetchone()
            )
            item["semantic_score"] = score
            results.append(item)
        return results
