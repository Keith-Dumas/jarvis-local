"""Read-only inbox coverage for Learning, independent of model token limits."""

import json
from collections import Counter

from .identity import OWNER_AUTHOR_SQL
from .instagram_people import is_ambiguous_sender
from .learning_dataset import END, MAX_REVIEWS, PREFIX, LearningDataset
from .read_snapshot import snapshot

PRIORITY = {"chatgpt": 0, "instagram": 1}
_CURRENT = (
    "coalesce(json_extract(r.metadata,'$.active_branch'),1)!=0"
    " AND coalesce(json_extract(r.metadata,'$.withdrawn'),0)=0"
)
# Aggregate a conversation before applying the alias and exclusion rules. This
# keeps temporary sorts local and avoids running identity SQL per message.
_BY_SENDER = (
    "WITH speakers AS ("
    " SELECT r.platform,r.kind,r.author,r.role,count(*) AS messages"
    " FROM import_records r INDEXED BY records_thread_time"
    " WHERE r.platform=? AND r.thread_id=? AND r.kind='message' AND "
    + _CURRENT
    + " GROUP BY r.author,r.role)"
    " SELECT r.author,r.role,r.messages,(" + OWNER_AUTHOR_SQL + ") AS owner FROM speakers r"
)


def _messages(connection, platform):
    messages = owner_messages = threads = 0
    # Include messages lacking a thread ID, without counting an empty thread
    # as a conversation. Jump over all rows in each indexed thread.
    thread = ""
    while True:
        has_messages = False
        for author, role, count, owner in connection.execute(_BY_SENDER, (platform, thread)):
            has_messages = True
            messages += count
            if not owner or (platform == "chatgpt" and role != "user"):
                continue
            if platform == "instagram" and is_ambiguous_sender(author, role):
                continue
            owner_messages += count
        if has_messages and thread.strip():
            threads += 1
        row = connection.execute(
            "SELECT thread_id FROM import_records INDEXED BY records_thread_time"
            " WHERE platform=? AND thread_id>? ORDER BY thread_id LIMIT 1",
            (platform, thread),
        ).fetchone()
        if not row:
            return messages, owner_messages, threads
        thread = row[0]


def _archives(connection):
    """Count each source platform just once per import, including mixed exports."""
    counts = Counter()
    for import_id, raw in connection.execute(
        "SELECT id,CASE WHEN json_valid(report) THEN CASE WHEN "
        "json_type(report,'$.categories')='object' THEN json_extract(report,'$.categories') "
        "END END FROM imports"
    ):
        if raw and raw != "{}":
            categories = json.loads(raw)
            counts.update(
                {key.partition("/")[0] for key, n in categories.items() if type(n) is int and n > 0}
            )
        else:
            # Older imports may lack category totals. Use only their origins.
            counts.update(
                row[0]
                for row in connection.execute(
                    "SELECT DISTINCT r.platform FROM record_origins o"
                    " CROSS JOIN import_records r ON r.id=o.record_id WHERE o.import_id=?",
                    (import_id,),
                )
            )
    return counts


def _reviews(connection):
    # Recheck approvals exactly as the trainer does. An edit, withdrawal or
    # changed sender decision can invalidate a formerly approved pair.
    counts = Counter()
    direct_threads = {}
    for (raw,) in connection.execute(
        "SELECT value FROM app_settings WHERE name>=? AND name<? LIMIT ?",
        (PREFIX, END, MAX_REVIEWS),
    ):
        example = LearningDataset._current(connection, json.loads(raw), direct_threads)
        counts[example["records"][-1]["platform"], example["state"]] += 1
    return counts


def _sources(connection):
    archives = _archives(connection)
    reviews = _reviews(connection)
    sources = {}
    for platform, kind in connection.execute(
        "SELECT DISTINCT platform,kind FROM import_records INDEXED BY import_records_kind"
    ):
        item = sources.setdefault(
            platform,
            {
                "platform": platform,
                "records": 0,
                "messages": 0,
                "owner_messages": 0,
                "threads": 0,
                "archives": archives[platform],
                "approved": reviews[platform, "approved"],
                "excluded": reviews[platform, "excluded"],
            },
        )
        if kind == "message":
            item["messages"], item["owner_messages"], item["threads"] = _messages(
                connection, platform
            )
            item["records"] += item["messages"]
        else:
            item["records"] += connection.execute(
                "SELECT count(*) FROM import_records r WHERE r.platform=? AND r.kind=? AND "
                + _CURRENT,
                (platform, kind),
            ).fetchone()[0]
    order = sorted(sources, key=lambda name: (PRIORITY.get(name, len(PRIORITY)), name))
    return [sources[name] for name in order if sources[name]["records"]]


def coverage(db):
    """Count current records, owner evidence and actual decisions, not eligible pairs.

    A manifest describes the imported file even after an excerpt is withdrawn.
    Approvals are revalidated, whereas a recorded exclusion remains an exclusion.
    The read snapshot stores only aggregate counts and expires on any commit.
    """
    with snapshot(db, "learning_coverage") as (connection, cache):
        if "sources" not in cache:
            cache["sources"] = _sources(connection)
        sources = [dict(source) for source in cache["sources"]]
    return {"sources": sources, "total_records": sum(source["records"] for source in sources)}
