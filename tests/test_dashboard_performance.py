"""Check dashboard query equivalence and scaling without reading a live profile."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from jarvis.dashboard import _pending_counts, _recent_conversations
from jarvis.database import Database


class DashboardReadTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.db = Database(Path(directory) / "synthetic.db")
        self.c = self.enterContext(self.db.connect())
        self.c.execute(
            """INSERT INTO import_records(
                   id,platform,kind,native_id,thread_id,title,author,role,content,created_at)
               VALUES ('r','synthetic','text','','','','','','Synthetic','')"""
        )

    def proposals(self, rows):
        self.c.executemany(
            """INSERT INTO memory_proposals(id,key,value,status,record_id,quote,method,created_at)
               VALUES (?,?,?,?,'r','Synthetic','test','')""",
            rows,
        )

    def test_count_keys_once_and_use_only_latest_pending_edits(self):
        self.assertEqual(_pending_counts(self.c), (0, 0))
        self.c.executemany(
            "INSERT INTO memories(key,value,source,created_at,updated_at) VALUES (?,?,'test','','')",
            [("match", "ok"), ("clash", "01"), ("both", "old"), ("no proposal", "other")],
        )
        self.proposals(
            [
                ("1", "match", "ok", "pending"),
                ("2", "match", "ok", "pending"),
                ("3", "match", "other", "approved"),
                ("4", "match", "other", "rejected"),
                ("5", "clash", "1", "pending"),
                ("6", "clash", "1", "pending"),
                ("7", "both", "old", "pending"),
                ("8", "both", "new", "pending"),
                ("9", "both", "third", "pending"),
                ("10", "unapproved", "É", "pending"),
                ("11", "match", "ok", "pending"),
                ("12", "Unapproved", "é", "pending"),
            ]
        )
        self.assertEqual(_pending_counts(self.c), (10, 2))
        self.c.executemany(
            """INSERT INTO memory_proposal_revisions(proposal_id,key,value,created_at)
               VALUES (?,?,?,'')""",
            [
                ("11", "match", "wrong"),
                ("11", "unapproved", "é"),
                ("4", "match", "still rejected"),
            ],
        )
        self.c.execute("PRAGMA query_only=ON")
        self.assertEqual(_pending_counts(self.c), (10, 3))

    def test_distinct_pending_keys_avoid_quadratic_database_work(self):
        # Compare SQLite instructions, not wall-clock time on a busy host.
        def work(n):
            self.c.execute("DELETE FROM memory_proposals")
            self.proposals((str(i), f"key-{i}", "same", "pending") for i in range(n))
            samples = 0

            def progress():
                nonlocal samples
                samples += 1
                return 0

            self.c.set_progress_handler(progress, 100)
            try:
                self.assertEqual(_pending_counts(self.c), (n, 0))
            finally:
                self.c.set_progress_handler(None, 0)
            return samples

        small, large = work(64), work(512)
        self.assertGreater(small, 0)
        self.assertLess(large, 16 * small)

    def test_recent_headers_preserve_updated_order_and_ties(self):
        self.assertEqual(_recent_conversations(self.c), [])
        self.c.executemany(
            "INSERT INTO conversations(title,created_at,updated_at) VALUES (?,'',?)",
            ((f"Chat {i}", str(i % 7)) for i in range(600)),
        )
        self.c.execute("UPDATE conversations SET updated_at='9' WHERE id=1")
        self.c.execute(
            """INSERT INTO messages(conversation_id,role,content,created_at)
               VALUES (1,'user','Synthetic private content','')"""
        )
        self.c.commit()
        self.c.execute("PRAGMA query_only=ON")
        recent = _recent_conversations(self.c)
        self.assertEqual(recent, self.db.conversations()[:5])
        self.assertEqual(recent[0]["id"], 1)
        self.assertEqual(set(recent[0]), {"id", "title", "created_at", "updated_at"})
