from __future__ import annotations

import json
import sqlite3

import test_release
from test_imports import export_message

from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.import_store import ImportStore


class ProposalReviewTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.imports = ImportService(self.settings, self.db)
        self.store = self.imports.store
        self.path = self.root / "conversations.json"
        self.path.write_text(json.dumps([export_message()]))
        self.imports.import_path(self.path)
        self.proposal = self.store.proposals()[0]

    def latest(self, status="all"):
        return next(p for p in self.store.proposals(status) if p["id"] == self.proposal["id"])

    def edit(self, value="Robin, the project owner", key="profile.name"):
        row = self.latest()
        return self.store.edit(row["id"], key, value, row["review_token"])

    def test_edit_preserves_original_evidence_and_needs_separate_approval(self):
        original = self.store.proposal_history(self.proposal["id"])["original"]
        result = self.edit()
        self.assertTrue(result["changed"])
        effective = self.latest()
        self.assertEqual(effective["value"], "Robin, the project owner")
        self.assertEqual(effective["original_value"], "Robin")
        self.assertTrue(effective["edited"])
        self.assertGreater(effective["revision"], 0)
        self.assertEqual(effective["status"], "pending")
        for field in ("id", "record_id", "quote", "method", "created_at"):
            self.assertEqual(effective[field], self.proposal[field])
        self.assertEqual(self.db.list_memories(), [])
        history = self.store.proposal_history(effective["id"])
        self.assertEqual(history["original"], original)
        self.assertEqual(history["total_revisions"], 1)
        self.assertEqual(history["revisions"][0]["id"], effective["revision"])
        self.store.review(effective["id"], "approve", effective["review_token"])
        memory = self.db.list_memories()[0]
        self.assertEqual(memory["value"], effective["value"])
        self.assertEqual(memory["source"], "approved_import:" + effective["id"])
        with self.db.connect() as c:
            event = json.loads(
                c.execute(
                    "SELECT detail FROM import_events WHERE action='memory_approve'"
                ).fetchone()[0]
            )
            self.assertEqual(event["revision"], effective["revision"])
            self.assertEqual(event["key"], effective["key"])
            self.assertEqual(event["value"], effective["value"])
            base = c.execute(
                "SELECT key,value,quote FROM memory_proposals WHERE id=?", (effective["id"],)
            ).fetchone()
            self.assertEqual(tuple(base), ("profile.name", "Robin", original["quote"]))

    def test_edit_replay_and_old_approval_tokens_fail_including_aba(self):
        original = self.proposal
        self.edit("Temporary draft")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.store.edit(original["id"], original["key"], "Replay", original["review_token"])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.store.review(original["id"], "approve", original["review_token"])
        self.edit(original["value"], original["key"])
        restored = self.latest()
        self.assertEqual(restored["value"], original["value"])
        self.assertNotEqual(restored["review_token"], original["review_token"])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.store.review(original["id"], "approve", original["review_token"])
        self.assertEqual(self.db.list_memories(), [])
        self.assertEqual(self.store.proposal_history(original["id"])["total_revisions"], 2)

    def test_changing_key_uses_target_memory_for_conflict_and_cas(self):
        self.db.upsert_memory("preferences.name", "Existing", "test")
        self.edit("New preference", "preferences.name")
        changed = self.latest()
        self.assertEqual(changed["original_key"], "profile.name")
        self.assertEqual(changed["current_value"], "Existing")
        self.assertTrue(changed["conflict"])
        self.db.upsert_memory("preferences.name", "Updated elsewhere", "test")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.store.review(changed["id"], "approve", changed["review_token"])
        latest = self.latest()
        self.store.review(latest["id"], "approve", latest["review_token"])
        memories = {m["key"]: m["value"] for m in self.db.list_memories()}
        self.assertEqual(memories, {"preferences.name": "New preference"})

    def test_changed_memory_source_also_invalidates_token(self):
        self.db.upsert_memory("profile.name", "Robin", "test")
        opened = self.latest()
        with self.db.connect() as c:
            c.execute("UPDATE memories SET source='manual correction' WHERE key='profile.name'")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.store.edit(opened["id"], "profile.name", "K", opened["review_token"])

    def test_memory_change_then_restore_does_not_revive_stale_token(self):
        self.db.upsert_memory("profile.name", "Robin", "test")
        opened = self.latest()
        self.db.upsert_memory("profile.name", "Temporary correction", "test")
        self.db.upsert_memory("profile.name", "Robin", "test")
        restored = self.latest()
        self.assertEqual(restored["current_value"], opened["current_value"])
        self.assertNotEqual(restored["memory_updated_at"], opened["memory_updated_at"])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.store.edit(opened["id"], "profile.name", "K", opened["review_token"])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.store.review(opened["id"], "approve", opened["review_token"])

    def test_withdrawn_or_inactive_source_cannot_edit_or_approve_but_can_reject(self):
        for metadata in ({"withdrawn": True}, {"active_branch": False}):
            with self.subTest(metadata=metadata):
                with self.db.connect() as c:
                    c.execute(
                        "UPDATE import_records SET metadata=? WHERE id=?",
                        (json.dumps(metadata), self.proposal["record_id"]),
                    )
                opened = self.latest()
                with self.assertRaisesRegex(ValueError, "withdrawn or is inactive"):
                    self.store.edit(opened["id"], "profile.name", "K", opened["review_token"])
                with self.assertRaisesRegex(ValueError, "withdrawn or is inactive"):
                    self.store.review(opened["id"], "approve", opened["review_token"])
        opened = self.latest()
        self.store.review(opened["id"], "reject", opened["review_token"])
        self.assertEqual(self.latest()["status"], "rejected")
        self.assertEqual(self.store.proposal_history(opened["id"])["total_revisions"], 0)
        self.assertEqual(self.db.list_memories(), [])

    def test_original_quote_is_rechecked_for_edit_and_approval(self):
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET content='Altered source' WHERE id=?",
                (self.proposal["record_id"],),
            )
        opened = self.latest()
        with self.assertRaisesRegex(ValueError, "quote is not present"):
            self.store.edit(opened["id"], "profile.name", "K", opened["review_token"])
        with self.assertRaisesRegex(ValueError, "quote is not present"):
            self.store.review(opened["id"], "approve", opened["review_token"])

    def test_reviewed_proposals_cannot_edit_or_review_again(self):
        for decision in ("approve", "reject"):
            with self.subTest(decision=decision):
                self.store.propose(
                    "test." + decision,
                    decision,
                    self.proposal["record_id"],
                    self.proposal["quote"],
                )
                opened = next(p for p in self.store.proposals() if p["key"] == "test." + decision)
                self.store.review(opened["id"], decision, opened["review_token"])
                with self.assertRaisesRegex(ValueError, "already reviewed"):
                    self.store.edit(opened["id"], opened["key"], "edited", opened["review_token"])
                with self.assertRaisesRegex(ValueError, "already reviewed"):
                    self.store.review(opened["id"], decision, opened["review_token"])

    def test_noop_edit_does_not_create_a_revision_or_change_token(self):
        opened = self.proposal
        result = self.store.edit(opened["id"], " profile.name ", " Robin ", opened["review_token"])
        self.assertEqual(result, {"ok": True, "changed": False, "proposal_id": opened["id"]})
        self.assertEqual(self.latest()["review_token"], opened["review_token"])
        self.assertEqual(self.store.proposal_history(opened["id"])["total_revisions"], 0)
        with self.db.connect() as c:
            self.assertEqual(
                c.execute(
                    "SELECT count(*) FROM import_events WHERE action='memory_edit'"
                ).fetchone()[0],
                0,
            )

    def test_invalid_edit_fields_and_unknown_history_are_rejected(self):
        for key, value in (
            (None, "K"),
            ("", "K"),
            ("x" * 121, "K"),
            ("k", None),
            ("k", " "),
            ("k", "x" * 4001),
        ):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, "Memory needs"):
                    self.store.edit(self.proposal["id"], key, value, self.proposal["review_token"])
        with self.assertRaisesRegex(ValueError, "not found"):
            self.store.proposal_history("missing")
        self.assertEqual(self.store.proposal_history(self.proposal["id"])["total_revisions"], 0)

    def test_original_dedup_survives_edits_and_effective_alternatives_are_correct(self):
        self.edit("Preferred name", "preferences.name")
        self.assertEqual(
            self.store.propose(
                "profile.name", "Robin", self.proposal["record_id"], self.proposal["quote"]
            ),
            0,
        )
        self.imports.retry(self.imports.store.batches()[0]["id"])
        self.assertEqual(len(self.store.proposals()), 1)
        self.store.propose(
            "preferences.name", "Alternative", self.proposal["record_id"], self.proposal["quote"]
        )
        self.assertTrue(all(p["alternatives"] for p in self.store.proposals()))
        other = next(p for p in self.store.proposals() if p["id"] != self.proposal["id"])
        self.store.edit(other["id"], other["key"], "Preferred name", other["review_token"])
        self.assertFalse(any(p["alternatives"] for p in self.store.proposals()))

    def test_failed_audit_write_rolls_back_revision_and_approval(self):
        with self.db.connect() as c:
            c.execute(
                "CREATE TRIGGER fail_memory_audit BEFORE INSERT ON import_events WHEN new.action LIKE 'memory_%' BEGIN SELECT RAISE(ABORT,'audit failed'); END"
            )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "audit failed"):
            self.edit()
        self.assertEqual(self.latest()["revision"], 0)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "audit failed"):
            self.store.review(self.proposal["id"], "approve", self.proposal["review_token"])
        self.assertEqual(self.latest()["status"], "pending")
        self.assertEqual(self.db.list_memories(), [])

    def test_history_keeps_newest_100_in_order_with_total_count(self):
        with self.db.connect() as c:
            c.executemany(
                "INSERT INTO memory_proposal_revisions(proposal_id,key,value,created_at) VALUES (?,?,?,?)",
                [
                    (self.proposal["id"], "profile.name", f"Revision {i}", "then")
                    for i in range(105)
                ],
            )
        history = self.store.proposal_history(self.proposal["id"])
        self.assertEqual(history["total_revisions"], 105)
        self.assertEqual(len(history["revisions"]), 100)
        self.assertEqual(history["revisions"][0]["value"], "Revision 5")
        self.assertEqual(history["revisions"][-1]["value"], "Revision 104")

    def test_schema_six_migration_preserves_rows_and_restores_revision_history(self):
        with self.db.connect() as c:
            c.execute("DROP VIEW effective_memory_proposals")
            c.execute("DROP TABLE memory_proposal_revisions")
            c.execute("PRAGMA user_version=6")
            tables = [
                r[0]
                for r in c.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'chunks_fts%'"
                )
            ]
            before = {
                name: [tuple(r) for r in c.execute('SELECT * FROM "' + name + '" ORDER BY rowid')]
                for name in tables
            }
        migrated = Database(self.db.path)
        with migrated.connect() as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 7)
            for name, rows in before.items():
                self.assertEqual(
                    rows,
                    [tuple(r) for r in c.execute('SELECT * FROM "' + name + '" ORDER BY rowid')],
                    name,
                )
        backups = list((self.root / "backups").glob("schema-6-*.sqlite3"))
        self.assertEqual(len(backups), 1)
        restored_v6 = Database.restore(backups[0], self.root / "restored-six")
        self.assertEqual(ImportStore(Database(restored_v6)).proposals()[0]["value"], "Robin")
        Database(self.db.path)
        self.assertEqual(len(list((self.root / "backups").glob("schema-6-*.sqlite3"))), 1)
        self.edit()
        snapshot = self.db.backup(self.root / "review.sqlite3")
        restored = Database.restore(snapshot, self.root / "restored-seven")
        other = ImportStore(Database(restored))
        self.assertEqual(
            other.proposal_history(self.proposal["id"]),
            self.store.proposal_history(self.proposal["id"]),
        )
        self.assertEqual(other.proposals(), self.store.proposals())

    def test_failed_schema_six_migration_rolls_back_additive_changes(self):
        with self.db.connect() as c:
            c.execute("DROP VIEW effective_memory_proposals")
            c.execute("DROP TABLE memory_proposal_revisions")
            c.execute("CREATE VIEW effective_memory_proposals AS SELECT 1")
            c.execute("PRAGMA user_version=6")
        with self.assertRaises(sqlite3.OperationalError):
            Database(self.db.path)
        with self.db.connect() as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 6)
            self.assertIsNone(
                c.execute(
                    "SELECT name FROM sqlite_master WHERE name='memory_proposal_revisions'"
                ).fetchone()
            )
            self.assertEqual(c.execute("SELECT value FROM memory_proposals").fetchone()[0], "Robin")


class ProposalReviewWebTests(test_release.WebTests):
    def test_edit_history_auth_strict_body_and_separate_approval(self):
        path = self.root / "conversations.json"
        path.write_text(json.dumps([export_message()]))
        self.app.imports.import_path(path)
        proposal = json.loads(self.request("/api/import-proposals")[1])[0]
        history_path = "/api/import-proposal-history/" + proposal["id"]
        self.assertEqual(self.request(history_path, headers={"Authorization": ""})[0], 403)
        body = {
            "id": proposal["id"],
            "key": "projects.jarvis",
            "value": "Build a personal memory assistant",
            "review_token": proposal["review_token"],
        }
        self.assertEqual(
            self.request("/api/import-proposal-edit", body, {"Authorization": ""})[0], 403
        )
        self.assertEqual(
            self.request("/api/import-proposal-edit", {**body, "quote": "replace quote"})[0], 400
        )
        self.assertEqual(self.request("/api/import-proposal-edit", body)[0], 200)
        self.assertEqual(self.request("/api/import-proposal-edit", body)[0], 400)
        self.assertEqual(self.db.list_memories(), [])
        history = json.loads(self.request(history_path)[1])
        self.assertEqual(history["original"]["key"], "profile.name")
        self.assertEqual(history["revisions"][0]["value"], body["value"])
        edited = json.loads(self.request("/api/import-proposals")[1])[0]
        self.assertEqual(edited["key"], body["key"])
        self.assertEqual(edited["original_key"], "profile.name")
        self.assertTrue(edited["edited"])
        self.assertEqual(
            self.request(
                "/api/import-review",
                {
                    "id": proposal["id"],
                    "decision": "approve",
                    "review_token": proposal["review_token"],
                },
            )[0],
            400,
        )
        self.assertEqual(
            self.request(
                "/api/import-review",
                {
                    "id": proposal["id"],
                    "decision": "approve",
                    "review_token": edited["review_token"],
                },
            )[0],
            200,
        )
        self.assertEqual(self.db.list_memories()[0]["value"], body["value"])
        self.assertEqual(self.request(history_path)[0], 200)
        self.assertEqual(self.request("/api/import-proposal-history/missing")[0], 400)
