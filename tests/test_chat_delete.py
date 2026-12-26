"""Permanent local chat deletion uses only isolated synthetic databases."""

import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from jarvis.database import Database
from jarvis.followup import prepare
from jarvis.projects import ProjectService


class ChatDeleteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = Database(self.root / "test.sqlite3")

    def snapshot(self, cid):
        page = self.db.transcript_page(cid)
        return {
            "updated_at": page["updated_at"],
            "last_message_id": page["messages"][-1]["id"] if page["messages"] else 0,
        }

    def test_erase_chat_and_private_log_fields_only(self):
        other = self.db.create_conversation("keep this")
        self.db.add_message(other, "user", "independent chat")
        self.db.log_tool("read_file", {"path": "other"}, True, True, "keep", other)
        preserved = self.db.transcript(other), self.db.recent_audit()[0]
        projects = ProjectService(self.db)
        project = projects.create("Unrelated files stay")
        cid = projects.new_conversation(project, "unique-marker-title")
        turn = self.db.start_turn(cid, {"model": "unique-marker-route"}, ["unique-marker-source"])
        self.db.add_message(cid, "user", "unique-marker-prompt", turn_id=turn)
        self.db.add_message(cid, "tool", "unique-marker-tool", turn_id=turn)
        self.db.add_message(
            cid, "assistant", "unique-marker-reply" * 1000, {"note": "unique-marker-meta"}, turn
        )
        self.db.finish_turn(turn, "complete")
        snapshot = self.snapshot(cid)
        self.db.rate_response(snapshot["last_message_id"], "good")
        for chat, call in ((cid, None), (None, turn), (cid, turn)):
            self.db.log_tool(
                "read_file",
                {"path": "unique-marker-path"},
                True,
                False,
                "unique-marker-error",
                chat,
                call,
            )
        self.db.upsert_memory("approved", "kept")
        external = self.root / "independent.txt"
        external.write_text("keep")
        backup = self.db.backup(self.root / "previous.sqlite3")
        original = backup.read_bytes()
        self.assertIn(b"unique-marker", original)

        result = self.db.delete_conversation(cid, **snapshot)

        self.assertEqual(result, {"deleted": True, "conversation_id": cid})
        with self.assertRaises(ValueError):
            self.db.transcript(cid)
        self.assertFalse(self.db.conversation_page(query="unique-marker")["items"])
        self.assertFalse(self.db.history(cid))
        self.assertIsNone(projects.for_conversation(cid))
        with self.db.connect() as connection:
            self.assertFalse(connection.execute("PRAGMA foreign_key_check").fetchall())
            self.assertFalse(connection.execute("SELECT * FROM turns").fetchall())
            self.assertEqual(connection.execute("SELECT id FROM projects").fetchone()[0], project)
        audit = self.db.recent_audit()
        self.assertEqual(len(audit), 4)
        for row in audit[:-1]:
            self.assertEqual(row["tool_name"], "read_file")
            self.assertEqual((row["approved"], row["success"]), (1, 0))
            self.assertEqual(row["arguments"], "{}")
            self.assertEqual(row["result_preview"], "")
            self.assertIsNone(row["conversation_id"])
            self.assertIsNone(row["turn_id"])
        self.assertEqual((self.db.transcript(other), audit[-1]), preserved)
        self.assertEqual(self.db.list_memories()[0]["value"], "kept")
        self.assertEqual(external.read_text(), "keep")
        self.assertEqual(backup.read_bytes(), original)
        self.assertNotIn(b"unique-marker", self.db.path.read_bytes())

    def test_invalid_or_stale_review_cannot_delete(self):
        cid = self.db.create_conversation("before")
        self.db.add_message(cid, "user", "first")
        old = self.snapshot(cid)
        self.db.rename_conversation(cid, "after")
        renamed = self.snapshot(cid)
        self.db.add_message(cid, "user", "second")
        current = self.snapshot(cid)
        for chat, review in (
            (cid, old),
            (cid, renamed),
            (cid, {**current, "updated_at": renamed["updated_at"]}),
            (cid, {**current, "last_message_id": old["last_message_id"]}),
            (cid, {**current, "updated_at": None}),
            (cid, {**current, "last_message_id": False}),
            (cid, {**current, "last_message_id": 2**63}),
            (True, current),
            (2**63, current),
            (cid + 1, current),
        ):
            with self.subTest(chat=chat, review=review), self.assertRaises(ValueError):
                self.db.delete_conversation(chat, **review)
        self.assertEqual(self.snapshot(cid), current)

    def test_running_turn_requires_explicit_orphan_check(self):
        cid = self.db.create_conversation("interrupted")
        self.db.start_turn(cid, {}, [])
        review = self.snapshot(cid)
        with self.assertRaisesRegex(ValueError, "active reply"):
            self.db.delete_conversation(cid, **review)
        self.db.delete_conversation(cid, **review, allow_orphaned=True)
        self.assertFalse(self.db.conversations())

    def test_deleted_ids_not_reused_by_chat_project_or_clarification(self):
        first = self.db.create_conversation("empty")
        latest = self.db.create_conversation("latest")
        self.db.add_message(latest, "user", "question")
        self.db.add_message(latest, "assistant", "answer")
        reviewed = self.snapshot(latest)
        self.db.delete_conversation(latest, **reviewed)
        self.db.delete_conversation(first, **self.snapshot(first))
        self.db = Database(self.db.path)
        projects = ProjectService(self.db)
        project_chat = projects.new_conversation(projects.create("Later"), "new")
        self.assertGreater(project_chat, latest)
        prepare(self.db, project_chat, "continue", threading.Event(), "auto")
        new_message_id = self.snapshot(project_chat)["last_message_id"]
        self.assertGreater(new_message_id, reviewed["last_message_id"])
        self.db.delete_conversation(
            project_chat, **self.snapshot(project_chat), allow_orphaned=True
        )
        new = self.db.create_conversation("ordinary")
        self.db.add_message(new, "user", "new")
        self.assertGreater(new, project_chat)
        self.assertGreater(self.snapshot(new)["last_message_id"], new_message_id)
        with self.assertRaises(ValueError):
            self.db.delete_conversation(latest, **reviewed)

    def test_failure_rolls_back_log_content_messages_and_id_counters(self):
        cid = self.db.create_conversation("title")
        self.db.add_message(cid, "user", "private")
        self.db.log_tool("read_file", {"path": "private"}, True, False, "error", cid)
        before = self.db.transcript(cid), self.db.recent_audit()
        with self.db.connect() as connection:
            connection.execute(
                "CREATE TRIGGER prevent_delete BEFORE DELETE ON conversations "
                "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
            )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic failure"):
            self.db.delete_conversation(cid, **self.snapshot(cid))
        self.assertEqual((self.db.transcript(cid), self.db.recent_audit()), before)
        with self.db.connect() as connection:
            self.assertFalse(
                connection.execute(
                    "SELECT 1 FROM app_settings WHERE name LIKE 'chat.deleted%'"
                ).fetchall()
            )

    def test_wal_reader_does_not_block_delete_or_restore_old_history(self):
        cid = self.db.create_conversation("old")
        with self.db.connect() as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM conversations").fetchall()
            self.db.delete_conversation(cid, **self.snapshot(cid))
            self.assertEqual(self.db.conversations(), [])
        self.assertEqual(Database(self.db.path).conversations(), [])
