"""Compare dashboard database reads on disposable synthetic data.

Run with PYTHONPATH=src .venv/bin/python scripts/benchmark_dashboard.py.
Medians cover the pending/conflict counts and the five recent conversation
headers separately. They exclude the inbox walk, web server and UI rendering.
"""

import json
import sqlite3
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from jarvis.dashboard import _pending_counts, _recent_conversations
from jarvis.database import Database


def previous_counts(c):
    pending = c.execute(
        "SELECT count(*) FROM effective_memory_proposals WHERE status='pending'"
    ).fetchone()[0]
    conflicts = c.execute(
        """SELECT count(DISTINCT p.key) FROM effective_memory_proposals p
           LEFT JOIN memories m ON m.key=p.key
           WHERE p.status='pending' AND ((m.value IS NOT NULL AND m.value!=p.value)
             OR EXISTS(SELECT 1 FROM effective_memory_proposals q WHERE q.key=p.key
                       AND q.status='pending' AND q.value!=p.value))"""
    ).fetchone()[0]
    return pending, conflicts


def compare(before, after, repeats=5):
    expected = before()
    if after() != expected:
        raise AssertionError("Results differ during warmup")
    times = [[], []]
    reads = before, after
    for i in range(repeats):
        for j in (i % 2, 1 - i % 2):
            start = perf_counter_ns()
            result = reads[j]()
            times[j].append((perf_counter_ns() - start) / 1e6)
            if result != expected:
                raise AssertionError("Results differ during timing")
    old, new = map(median, times)
    return {"before_ms": round(old, 4), "after_ms": round(new, 4), "speedup": round(old / new, 2)}


def populate(c, size, mixed=False):
    c.execute("DELETE FROM memory_proposal_revisions")
    c.execute("DELETE FROM memory_proposals")
    c.execute("DELETE FROM memories")
    for i in range(size):
        key = f"fact-{i // 4 if mixed else i}"
        value = "alternative" if mixed and i % 12 == 1 else "same"
        c.execute(
            """INSERT INTO memory_proposals(id,key,value,record_id,quote,method,created_at)
               VALUES (?,?,?,'r','Synthetic','test','')""",
            (str(i), key, value),
        )
        if i % 10 == 0:
            c.execute(
                """INSERT INTO memory_proposal_revisions(proposal_id,key,value,created_at)
                   VALUES (?,?,?,'')""",
                (str(i), key, "edited"),
            )
        if mixed and i % 16 == 0:
            c.execute(
                """INSERT INTO memories(key,value,source,created_at,updated_at)
                   VALUES (?,'approved','synthetic','','')""",
                (key,),
            )


def main():
    report = {"sqlite": sqlite3.sqlite_version, "median_of": 5}
    with TemporaryDirectory() as directory:
        db = Database(Path(directory) / "synthetic.db")
        with db.connect() as c:
            c.execute(
                """INSERT INTO import_records(
                   id,platform,kind,native_id,thread_id,title,author,role,content,created_at)
                   VALUES ('r','synthetic','text','','','','','','Synthetic','')"""
            )
            c.executemany(
                "INSERT INTO conversations(title,created_at,updated_at) VALUES (?,'',?)",
                ((f"Chat {i}", f"{i // 2:08d}") for i in range(5000)),
            )
            c.commit()
            # The old dashboard opened another connection to retrieve 500 rows.
            report["conversation_headers_5000"] = compare(
                lambda: db.conversations()[:5], lambda: _recent_conversations(c)
            )
            for n, mixed in [(0, False), (1, False), (100, False), (1000, False), (1000, True)]:
                populate(c, n, mixed)
                c.commit()
                label = "mixed" if mixed else "distinct"
                report[f"pending_{label}_{n}"] = compare(
                    lambda: previous_counts(c), lambda: _pending_counts(c)
                )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
