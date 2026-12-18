"""Inbox reuse, bounded tools and trial fit with synthetic data only."""

import json
import threading
import zipfile
from unittest.mock import patch

import test_release

from jarvis import archive_coverage, qwen4, qwen4_dataset, qwen4_trial
from jarvis.import_service import ImportService
from jarvis.inbox_organizer import InboxOrganizer


class PriorityTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.imports = ImportService(self.settings, self.db)
        self.organizer = InboxOrganizer(self.imports)

    def test_reuse_receipt_only_for_unchanged_preview(self):
        path = self.settings.inbox / "small.txt"
        path.write_text("cedar")
        result = self.imports.import_path(path)
        with patch(
            "jarvis.inbox_organizer.hashlib.file_digest", side_effect=AssertionError("rehashed")
        ):
            self.assertEqual(self.organizer.preview(path.name)["sha256"], result["id"])
        path.write_text("maple")
        self.assertNotEqual(self.organizer.preview(path.name)["sha256"], result["id"])
        with self.assertRaises(ValueError):
            self.organizer.move(path.name, result["id"])
        self.assertEqual(path.read_text(), "maple")
        with self.assertRaisesRegex(ValueError, "needs more time"):
            self.organizer.preview(path.name, deadline=0)
        cancel = threading.Event()
        cancel.set()
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.organizer.preview(path.name, cancel=cancel)

    def test_legacy_receipt_reuses_validated_headers_only_until_file_changes(self):
        from jarvis.inbox_classification import inspect_file

        path = self.settings.inbox / "legacy-archive.zip"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("a.txt", "a")
        self.imports.import_path(path)
        with self.db.connect() as c:
            c.execute("UPDATE imports SET report=json_remove(report,'$.file_metadata')")
        with patch("jarvis.inbox_organizer.inspect_file", wraps=inspect_file) as inspect:
            first = self.organizer.preview(path.name)
            first["sample_members"].append("changed")
            second = self.organizer.preview(path.name)
            self.assertEqual(second["sample_members"], ["a.txt"])
            self.assertEqual(inspect.call_count, 1)
            with zipfile.ZipFile(path, "a") as z:
                z.writestr("b.txt", "b")
            self.assertEqual(self.organizer.preview(path.name)["archive_members"], 2)
            self.assertEqual(inspect.call_count, 2)

    def test_archive_cache_expires_and_survives_caller_mutation(self):
        path = self.settings.inbox / "bundle.zip"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("note.txt", "Example")
        self.imports.import_path(path)
        with patch.object(archive_coverage, "_aggregate", wraps=archive_coverage._aggregate) as fn:
            first = archive_coverage.inspect(self.organizer, path.name)
            first["counts"][0]["count"] = -1
            second = archive_coverage.inspect(self.organizer, path.name)
            self.assertEqual(second["counts"][0]["count"], 1)
            self.assertEqual(fn.call_count, 1)
            with self.db.connect() as db:
                db.execute("UPDATE imports SET status='partial'")
            self.assertEqual(
                archive_coverage.inspect(self.organizer, path.name)["status"], "partial"
            )
            self.assertEqual(fn.call_count, 2)
        with self.assertRaisesRegex(ValueError, "inspection stopped"):
            archive_coverage.inspect(self.organizer, path.name, deadline=0)

    def test_repeated_model_inbox_requests_end_without_narrowing_approval_tools(self):
        self.tools.inbox = self.organizer

        def stream(model, messages, tools, cancel):
            names = {t["function"]["name"] for t in tools}
            if messages[-1]["role"] == "user":
                self.assertIn("inbox_list", names)
                call = {"function": {"name": "inbox_list", "arguments": {}}}
                yield {"message": {"tool_calls": [call, call]}, "done": True}
            else:
                self.assertNotIn("inbox_list", names)
                self.assertIn("inbox_move", names)
                self.assertFalse(json.loads(messages[-1]["content"])["ok"])
                yield {"message": {"content": "Done"}, "done": True}

        from jarvis.tools import ToolExecutor

        self.agent.tools = ToolExecutor(
            self.workspace, self.db, self.retriever, inbox=self.organizer
        )
        with (
            patch.object(self.provider, "models", return_value=[qwen4.MODEL]),
            patch.object(self.provider, "chat_stream", side_effect=stream),
            patch("jarvis.routing.available_memory_gib", return_value=40),
            patch.object(self.organizer, "discover", wraps=self.organizer.discover) as read,
        ):
            self.assertEqual(
                self.agent.ask(
                    "List inbox", self.agent.new_conversation(), lambda *_: False, model=qwen4.MODEL
                ),
                "Done",
            )
            self.assertEqual(read.call_count, 1)

    def test_trial_lengths_reject_only_when_a_split_is_exhausted(self):
        pairs = [
            {"id": str(n), "question": "A", "answer": "B", "group": group}
            for n, group in enumerate(["a", "b", "a"])
        ]
        selected = {
            "pairs": pairs,
            "holdout_groups": ["b"],
            "train_count": 2,
            "evaluation_count": 1,
            "digest": "a" * 64,
        }
        with (
            patch.object(qwen4_dataset, "preview", return_value=selected),
            patch("jarvis.qwen4_lengths.preflight", return_value=[64, 63, 65]) as count,
        ):
            fit = qwen4_dataset.trial_fit(qwen4.MODEL, pairs, ["b"])
            self.assertEqual(
                (fit["train_count"], fit["evaluation_count"], fit["skipped"]), (1, 1, 1)
            )
            rows, _ = qwen4_trial.prepare(None, qwen4.MODEL, "reviewed", "a" * 64)
            self.assertEqual(len(rows), 3)
            count.return_value = [64, 65, 50]
            with self.assertRaisesRegex(ValueError, "shorter examples"):
                qwen4_trial.prepare(None, qwen4.MODEL, "reviewed", "a" * 64)
            count.return_value = None
            self.assertIsNone(qwen4_dataset.trial_fit(qwen4.MODEL, pairs, ["b"]))
