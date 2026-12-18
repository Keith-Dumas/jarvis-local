"""Exact cosine search with bounded RAM, using compact vectors and a top-k heap."""

import heapq
import json
import math
import struct
from copy import copy
from time import monotonic

from .knowledge import FIELDS, JOINS, filters_sql
from .ollama import OllamaClient, OllamaError
from .search_query import SearchLimit


def cosine_similarity(left, right):
    if len(left) != len(right) or not left:
        return -1.0
    norm = math.sqrt(sum(a * a for a in left) * sum(b * b for b in right))
    return sum(a * b for a, b in zip(left, right)) / norm if norm else -1.0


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
        for chunk, name, dim, blob, text in values:
            c.execute(
                "INSERT OR REPLACE INTO semantic_vectors SELECT id,?,?,? FROM chunks WHERE id=? AND text=?",
                (name, dim, blob, chunk, text),
            )
        if checkpoint:
            job_id, progress = checkpoint
            c.execute(
                "UPDATE background_jobs SET progress=? WHERE id=?", (json.dumps(progress), job_id)
            )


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
        best = []

        def consider(row):
            if deadline is not None and monotonic() >= deadline:
                raise SearchLimit()
            try:
                other = (
                    struct.unpack("<" + "f" * row["dimensions"], row["vector"])
                    if row["vector"]
                    else json.loads(row["embedding"])
                )
                score = cosine_similarity(vector, other)
                if math.isfinite(score) and score >= 0.35:
                    heapq.heappush(best, (score, row["id"]))
                    if len(best) > limit:
                        heapq.heappop(best)
            except (ValueError, TypeError, struct.error):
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
