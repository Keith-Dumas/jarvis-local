"""Measure local Library operations on disposable synthetic databases.

Run from a checkout with Python 3.11+, SQLite FTS5 and the JARVIS dependencies.
    PYTHONPATH=src .venv/bin/python scripts/benchmark_library_hotspots.py
For a comparison, run this same script with PYTHONPATH pointing to the other
checkout's src. Compare medians and result digests only at matching sizes.
All inputs and record mirrors live in temporary directories. No real library,
inbox, model, credentials or network connections are needed. Allow about
250 MiB of temporary disk space for a full run. Times exclude fixture setup.
"""

import argparse
import hashlib
import json
import sqlite3
import struct
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace

from jarvis import semantic
from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.import_store import ImportStore
from jarvis.importers.formats import Record
from jarvis.knowledge import conversation_attribution, neighbors
from jarvis.retrieval import Retriever
from jarvis.search_query import SearchLimit

PROJECT = "a" * 32
SOURCE = "a" * 64


def measure(operation, repeats=5, *, warm=True):
    """Run one warmup on reads, reporting deadlines separately from elapsed times."""
    times = []
    try:
        expected = operation() if warm else None
        for _ in range(repeats):
            start = perf_counter()
            result = operation()
            times.append(1000 * (perf_counter() - start))
            if expected is None:
                expected = result
            if not expected or result != expected:
                raise RuntimeError("Empty or inconsistent synthetic results")
    except SearchLimit:
        return {"status": "search_limit"}
    data = json.dumps(expected, sort_keys=True).encode()
    return {"median_ms": round(median(times), 3), "digest": hashlib.sha256(data).hexdigest()[:12]}


def seed(c, count):
    c.execute(
        """WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x<?)
        INSERT INTO documents(id,path,sha256,mime_type,ingested_at)
        SELECT x,'import://synthetic/'||x,printf('%064x',x),'text/plain','2026-09-01' FROM n""",
        (count,),
    )
    c.execute(
        """INSERT INTO chunks(document_id,ordinal,start_line,end_line,text)
        SELECT id,0,1,1,'Cedar '||id||' synthetic'||
        CASE WHEN id%2=0 THEN ' autumn' ELSE '' END FROM documents"""
    )
    c.execute(
        """INSERT INTO import_records(id,platform,kind,native_id,thread_id,title,author,role,
                                         occurred_at,content,document_id,created_at)
        SELECT sha256,'synthetic','message',id,
               CASE WHEN id%2000=0 THEN 'second' ELSE 'main' END,'Messages',
               CASE WHEN id%2000=0 THEN 'Frost' WHEN id%2=0 THEN 'Juniper' ELSE 'River' END,
               'user',datetime('2026-09-01','+'||id||' seconds'),'Cedar',id,ingested_at
        FROM documents"""
    )
    add_import(c)
    c.execute("INSERT INTO record_origins SELECT ?,id,'main','row' FROM import_records", (SOURCE,))
    c.execute("INSERT INTO projects VALUES (?,'work','','active',1,'now','now')", (PROJECT,))
    c.execute(
        "INSERT INTO project_links VALUES ('main',?,'thread','synthetic','main','demo','now')",
        (PROJECT,),
    )
    c.execute("INSERT INTO conversations VALUES (1,'Example','then','then')")
    c.execute(
        "INSERT INTO turns SELECT sha256,1,'complete','{}','[]',NULL,'now','now' FROM documents"
    )
    c.execute("INSERT INTO messages SELECT id,1,'user','Chat','now','{}',sha256 FROM documents")


def add_import(c):
    c.execute(
        "INSERT INTO imports VALUES (?,'demo.zip','fixture',1234,'complete','{}','2026-09-01','2026-09-01')",
        (SOURCE,),
    )


def reads(root, count):
    db = Database(root / "reads.sqlite3")
    with db.connect() as c:
        seed(c, count)
    store = ImportStore(db)
    thread = {"platform": "synthetic", "thread_id": "second"}
    sender = {"platform": "synthetic", "author": "Juniper"}
    focus = f"{min(15555, count - 3):064x}"
    retriever = Retriever(db, None, "")
    return {
        "page_thread": measure(lambda: store.records_page(query="Cedar", filters=thread, limit=10)),
        "page_author": measure(lambda: store.records_page(query="Cedar", filters=sender)),
        "page_import": measure(lambda: store.records_page(query="Cedar", import_id=SOURCE)),
        "page_keyword": measure(lambda: store.records_page(query="autumn")),
        "chat_history": measure(lambda: db.transcript_page(1, limit=80)),
        "project_roster": measure(
            lambda: conversation_attribution(db, "synthetic", "main", PROJECT)
        ),
        "project_context": measure(lambda: neighbors(db, focus, project_id=PROJECT)),
        "project_search": measure(
            lambda: retriever.search("Cedar", 5, {"project_id": PROJECT}, semantic=False)
        ),
    }


def indexing(root, batch):
    db = Database(root / "index.sqlite3")
    settings = SimpleNamespace(home=root, workspace=root / "workspace", inbox=root / "inbox")
    service = ImportService(settings, db)
    with db.connect() as c:
        add_import(c)
    rows = [
        (
            Record(
                "fixture",
                "message",
                str(i),
                "main",
                "sample",
                "author",
                "user",
                None,
                f"Example {i}",
                f"row {i}",
            ),
            "fixture.txt",
        )
        for i in range(batch)
    ]
    results = {}
    for case, items in [("fresh", rows), ("duplicate", rows), ("repeated", [rows[0]] * batch)]:
        times = []
        for _ in range(7):
            if case == "fresh":
                for record, _ in items:
                    record.native_id += "x"
            start = perf_counter()
            report = service._commit(SOURCE, items, 1, [], [])
            times.append(1000 * (perf_counter() - start))
            expected = batch if case == "fresh" else 0
            if (
                report["view_errors"]
                or report["new_records"] != expected
                or report["duplicates"] != batch - expected
            ):
                raise RuntimeError("Unexpected synthetic commit report")
        results[case] = {"median_ms": round(median(times), 3)}
    if sum(1 for _ in service.organized.rglob("*.md")) != 7 * batch:
        raise RuntimeError("Unexpected mirror count")
    with db.connect() as c:
        c.execute(
            "INSERT INTO semantic_vectors SELECT id,'model',768,? FROM chunks",
            (struct.pack("<768f", *([0.033] * 768)),),
        )
    provider = SimpleNamespace(embed=lambda model, query: [[0.045] * 768])
    results["vector"] = measure(
        lambda: semantic.search(db, provider, "model", "subject", 5), 4, warm=False
    )
    return results


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--quick", action="store_true", help="Use a tenth of the rows and vectors")
    args = parser.parse_args()
    count, batch = (5000, 100) if args.quick else (50000, 1000)
    with TemporaryDirectory(prefix="library-benchmark-") as folder:
        root = Path(folder)
        report = dict(
            synthetic=True,
            sqlite=sqlite3.sqlite_version,
            rows=count,
            batch=batch,
            vectors=7 * batch,
            reads=reads(root, count),
            indexing=indexing(root, batch),
        )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
