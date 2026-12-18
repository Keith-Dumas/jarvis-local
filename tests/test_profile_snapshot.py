"""Profile snapshots retain evidence and conflict semantics without per-fact queries."""

import json
from contextlib import contextmanager
from unittest.mock import patch

from test_library_paging import LibraryFixture

from jarvis.evidence import current_record
from jarvis.profile import ProfileService, token


class ProfileSnapshotTests(LibraryFixture):
    def setUp(self):
        super().setUp()
        self.profile = ProfileService(self.db)
        self.quote = "I use Cedar for editing."
        self.stamp = "2020-03-01T10:00:00+00:00"
        self.record_id = self.record(
            1, platform="chatgpt", author="Juniper", content=self.quote, occurred_at=self.stamp
        )
        self.store.propose("editor", "Cedar", self.record_id, self.quote)
        approved = self.store.proposals()[0]
        self.store.review(approved["id"], "approve", approved["review_token"])
        self.profile.update("theme", "Light", token(None))

    def test_evidence_eligibility_changes_without_changing_the_review_token(self):
        with self.db.connect() as c:
            saved = c.execute("SELECT * FROM memories WHERE key='editor'").fetchone()
        original_token = token(saved)
        expected = {
            "quote": self.quote,
            "record_id": self.record_id,
            "platform": "chatgpt",
            "author": "Juniper",
            "occurred_at": self.stamp,
        }
        for metadata, eligible in (
            ({}, True),
            ({"withdrawn": True}, False),
            ({"withdrawn": False, "active_branch": False}, False),
            ({"active_branch": True, "withdrawn": True}, False),
            ({"active_branch": True}, True),
        ):
            with self.subTest(metadata=metadata):
                with self.db.connect() as c:
                    c.execute(
                        "UPDATE import_records SET metadata=? WHERE id=?",
                        (json.dumps(metadata), self.record_id),
                    )
                    self.assertIs(current_record(c, self.record_id), eligible)
                editor, theme = self.profile.snapshot()["facts"]
                self.assertEqual(editor["evidence"], expected)
                self.assertIs(editor["evidence_current"], eligible)
                self.assertTrue(editor["older_than_year"])
                self.assertEqual(editor["review_token"], original_token)
                self.assertNotIn("metadata", editor)
                self.assertIsNone(theme["evidence"])
                self.assertTrue(theme["evidence_current"])
        self.profile.update("editor", "Pine", original_token)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.profile.update("editor", "Stale edit", original_token)

    def test_conflicts_use_latest_revision_and_first_ten_differences_per_key(self):
        before = self.profile.snapshot()["facts"]
        with self.db.connect() as c:
            # Insert in reverse time order and revise both keys and values. The
            # rejected proposal and equal value must not consume either limit.
            for index in reversed(range(16)):
                ident = f"{100 - index:064x}"
                created = f"2025-01-01T00:00:{index:02}+00:00"
                status = "rejected" if index == 0 else "pending"
                c.execute(
                    """INSERT INTO memory_proposals
                       (id,key,value,record_id,quote,method,status,created_at)
                       VALUES (?,'theme',?, ?,?,'user_selected',?,?)""",
                    (ident, f"Draft {index}", self.record_id, self.quote, status, created),
                )
                key = "theme" if index == 15 else "editor"
                value = "Cedar" if index == 1 else f"Choice {index}"
                c.executemany(
                    """INSERT INTO memory_proposal_revisions(proposal_id,key,value,created_at)
                       VALUES (?,?,?,?)""",
                    [(ident, "editor", "Old draft", created), (ident, key, value, created)],
                )
        editor, theme = self.profile.snapshot()["facts"]
        self.assertEqual(
            editor["conflicts"],
            [
                {
                    "id": f"{100 - index:064x}",
                    "value": f"Choice {index}",
                    "record_id": self.record_id,
                    "quote": self.quote,
                }
                for index in range(2, 12)
            ],
        )
        self.assertEqual([r["value"] for r in theme["conflicts"]], ["Choice 15"])
        for old, new in zip(before, (editor, theme), strict=True):
            self.assertEqual(old["review_token"], new["review_token"])

    def test_query_count_is_bounded_as_imported_facts_grow(self):
        connect = self.db.connect
        statements = []

        @contextmanager
        def traced():
            with connect() as c:
                c.set_trace_callback(statements.append)
                yield c

        def measure(expected_count):
            statements.clear()
            with patch.object(self.db, "connect", traced):
                facts = self.profile.snapshot()["facts"]
            self.assertEqual(len(facts), expected_count)
            self.assertEqual(sum(bool(f["evidence"]) for f in facts), expected_count - 1)
            self.assertGreater(len(statements), 0)
            self.assertLessEqual(len(statements), 6)
            return len(statements)

        small = measure(2)
        with self.db.connect() as c:
            for index in range(100):
                ident = f"{index + 1000:064x}"
                record_id = f"{index + 2000:064x}"
                key = f"field.{index}"
                c.execute(
                    """INSERT INTO import_records
                       (id,platform,kind,native_id,thread_id,title,author,role,content,created_at)
                       VALUES (?,'chatgpt','message',?,'one','Note','Juniper','user',?,?)""",
                    (record_id, str(index), self.quote, self.stamp),
                )
                c.execute(
                    """INSERT INTO memory_proposals
                       (id,key,value,record_id,quote,method,status,created_at)
                       VALUES (?,?,'Cedar',?,?,'user_selected','approved',?)""",
                    (ident, key, record_id, self.quote, self.stamp),
                )
                c.execute(
                    """INSERT INTO memories(key,value,source,created_at,updated_at)
                       VALUES (?,'Cedar',?,?,?)""",
                    (key, "approved_import:" + ident, self.stamp, self.stamp),
                )
        self.assertEqual(measure(102), small)
