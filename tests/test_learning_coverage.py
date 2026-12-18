"""Exercise inbox training coverage using disposable records only."""

import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from test_instagram_people import InstagramFixture

from jarvis import learning_coverage
from jarvis.identity import OwnerIdentityService, exclude_account
from jarvis.learning_coverage import coverage
from jarvis.learning_dataset import LearningDataset
from jarvis.read_snapshot import snapshot


class CoverageTests(InstagramFixture):
    def add(
        self, n, platform, kind="message", *, thread="chat", author="user", role="user", **flags
    ):
        with self.db.connect() as db:
            db.execute(
                "INSERT INTO import_records"
                "(id,platform,kind,native_id,thread_id,title,author,role,content,created_at,metadata)"
                " VALUES (?,?,?,'',?,'Private title',?,?,'Private text','2026-01-01',?)",
                (f"{n:064x}", platform, kind, thread, author, role, json.dumps(flags)),
            )

    def test_order_visibility_and_authorship(self):
        self.assertEqual(coverage(self.db), {"sources": [], "total_records": 0})
        self.add(1, "github", "code")
        self.add(2, "documents", "record")
        self.add(3, "documents", "record", withdrawn=True)
        self.add(4, "files", "attachment", active_branch=False)
        self.add(5, "chatgpt")
        self.add(6, "chatgpt", author="Robin", role="assistant")
        self.add(7, "chatgpt", author="Robin", role="unknown")
        self.add(8, "chatgpt", thread="retired", withdrawn=True)
        self.add(9, "chatgpt", thread="branch", active_branch=False)
        self.add(10, "chatgpt", thread="")
        self.add_thread("direct", ["Casey", "Robin", "Avery", "Instagram User"])
        self.add(11, "instagram", "media")
        with self.db.connect() as db:
            db.execute("INSERT INTO import_identities VALUES ('instagram','Instagram User','now')")
        result = coverage(self.db)
        self.assertEqual(result["total_records"], 11)
        rows = result["sources"]
        self.assertEqual(
            [r["platform"] for r in rows], ["chatgpt", "instagram", "documents", "github"]
        )
        self.assertEqual(
            rows[0],
            dict(
                platform="chatgpt",
                records=4,
                messages=4,
                owner_messages=2,
                threads=1,
                archives=0,
                approved=0,
                excluded=0,
            ),
        )
        self.assertEqual(
            rows[1],
            dict(
                platform="instagram",
                records=5,
                messages=4,
                owner_messages=2,
                threads=1,
                archives=1,
                approved=0,
                excluded=0,
            ),
        )
        for source in rows[2:]:
            self.assertEqual(source["records"], 1)
            self.assertEqual(source["threads"], 0)
            self.assertEqual(source["owner_messages"], 0)
        for marker in ["Casey", "Private text", "Private title", "Robin", "direct"]:
            self.assertNotIn(marker, json.dumps(result))
        with self.db.connect() as db:
            exclude_account(db, "instagram", "robin")
            exclude_account(db, "chatgpt", "user")
        self.assertEqual([r["owner_messages"] for r in coverage(self.db)["sources"]], [0, 1, 0, 0])

    def test_current_approvals_exclusions_and_withdrawal(self):
        self.add_thread("pair", ["Casey", "Robin", "Casey", "Robin"])
        dataset = LearningDataset(self.db)
        first, second = dataset.candidates({"platform": "instagram"})["candidates"]
        for pair, decision in [(first, "approve"), (second, "exclude")]:
            dataset.review_style(pair["records"][-1]["id"], pair["revision"], decision)

        def counts():
            row = coverage(self.db)["sources"][0]
            return row["approved"], row["excluded"], row["owner_messages"]

        self.assertEqual(counts(), (1, 1, 2))
        owner = OwnerIdentityService(self.db)
        owner.replace_aliases([], owner.snapshot()["review_token"])
        self.assertEqual(counts(), (0, 1, 0))
        owner.replace_aliases(["Robin"], owner.snapshot()["review_token"])
        self.assertEqual(counts(), (1, 1, 2))
        with self.db.connect() as db:
            db.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',1) WHERE id=?",
                (first["records"][-1]["id"],),
            )
        self.assertEqual(counts(), (0, 1, 1))
        dataset.remove(second["id"], second["revision"])
        self.assertEqual(counts(), (0, 0, 1))

    def test_grounded_and_mixed_archive_counts(self):
        self.add(1, "documents", "record")
        self.add(2, "github", "document")
        with self.db.connect() as db:
            mixed = {"categories": {"github/code": 5, "github/document": 1, "documents/record": 1}}
            for ident, report in [("mixed", mixed), ("legacy", {})]:
                db.execute(
                    "INSERT INTO imports VALUES (?, 'sample.zip','private', 10, 'complete', ?, 'now','now')",
                    (ident, json.dumps(report)),
                )
            for member in ("notes/a", "notes/b"):
                db.execute(
                    "INSERT INTO record_origins VALUES ('legacy',?,?,'loc')", (f"{1:064x}", member)
                )
        dataset = LearningDataset(self.db)
        source = (f"{1:064x}", "Private text", "What is in this note?", "A private note.")
        example = dataset.grounded(*source)
        dataset.review_grounded(*source, example["revision"], "approve")
        docs, github = coverage(self.db)["sources"]
        self.assertEqual((docs["archives"], docs["approved"]), (2, 1))
        self.assertEqual((github["archives"], github["approved"]), (1, 0))
        with self.db.connect() as db:
            db.execute("UPDATE import_records SET content='Revised excerpt'")
        self.assertEqual(coverage(self.db)["sources"][0]["approved"], 0)

    def test_concurrent_snapshot_isolated_bounded_and_invalidated(self):
        self.add_thread("chat", ["Taylor", "Robin"])
        with patch.object(learning_coverage, "_sources", wraps=learning_coverage._sources) as scan:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(coverage, [self.db] * 8))
            self.assertEqual(scan.call_count, 1)
            results[0]["sources"][0]["records"] = 99
            results[1]["sources"].clear()
            self.assertEqual(coverage(self.db), results[-1])
            with snapshot(self.db, "learning_coverage") as (db, cache):
                self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)
                self.assertNotIn("Taylor", json.dumps(cache))
            self.add_thread("chat2", ["Avery", "Casey"])
            self.assertEqual(coverage(self.db)["sources"][0]["threads"], 2)
            self.assertEqual(scan.call_count, 2)
