"""Automatic checks must stay local, small, auditable and revocable."""

import json
from unittest.mock import patch

import test_imports
import test_release

from jarvis import inbox_memory, qwen4
from jarvis.background import BackgroundJobs
from jarvis.import_service import ImportService
from jarvis.profile import ProfileService


class InboxMemoryTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.service = ImportService(self.settings, self.db)
        self.jobs = BackgroundJobs(self.agent)
        self.enterContext(patch.object(qwen4, "assets", return_value=True))

    def chat(self, data):
        path = self.root / "conversations.json"
        path.write_text(json.dumps(data))
        result = self.service.import_path(path)
        self.assertEqual(result["status"], "complete", result["report"].get("error"))
        return result["report"]

    def social(self, authors):
        path = self.root / "instagram_messages.json"
        path.write_text(
            json.dumps(
                {
                    "title": "Chat",
                    "thread_path": "one",
                    "participants": [{"name": a} for a in authors],
                    "messages": [
                        {
                            "sender_name": a,
                            "timestamp_ms": 1000 + i,
                            "content": "I prefer a shorter answer from " + a + ".",
                        }
                        for i, a in enumerate(authors)
                    ],
                }
            )
        )
        result = self.service.import_path(path)
        self.assertEqual(result["status"], "complete")
        return result["report"]

    def native(self, messages, cancel, **kwargs):
        self.assertEqual(kwargs["model"], qwen4.ABLITERATED_MODEL)
        self.assertNotIn("tools", kwargs)
        examples = json.loads(messages[-1]["content"])
        proposals = [
            {
                "record_id": r["record_id"],
                "quote": r["text"],
                "key": "preferences.length",
                "value": "short",
            }
            for r in examples
        ]
        yield {"message": {"content": json.dumps({"proposals": proposals})}, "done": True}

    def enable(self):
        inbox_memory.configure(self.jobs, qwen4.ABLITERATED_MODEL)

    def test_off_and_no_backfill_or_untrusted_scope(self):
        self.assertEqual(inbox_memory.status(self.db)["model"], "")
        old = test_imports.export_message("I prefer the old format.", ident="old")
        self.assertNotIn("memory_preview", self.chat([old]))
        self.assertFalse(self.jobs.list())
        for model in [None, "ollama", "unknown", ["invalid"]]:
            with self.assertRaises(ValueError):
                inbox_memory.configure(self.jobs, model)
        with self.assertRaises(ValueError):
            self.jobs.enqueue("memory", {"inbox_model": qwen4.MODEL, "record_ids": []})
        self.enable()
        report = self.chat(
            [
                old,
                test_imports.export_message(
                    "I prefer short answers.\nUnrelated private detail.", ident="new"
                ),
            ]
        )
        self.assertEqual(report["memory_preview"]["candidates"], 1)
        job = self.jobs.next_job()
        self.assertNotIn("short answers", json.dumps(job))
        with (
            patch.object(qwen4, "chat_stream", side_effect=self.native) as check,
            patch.object(self.provider, "chat_stream") as external,
        ):
            self.jobs.step(job)
            external.assert_not_called()
            check.assert_called_once()
            payload = check.call_args.args[0][1]["content"]
            self.assertIn("short answers", payload)
            self.assertNotIn("Unrelated", payload)
            self.assertNotIn("old format", payload)
        self.assertEqual(self.jobs.list()[0]["status"], "complete")
        self.assertEqual(len(self.service.store.proposals()), 1)
        self.assertFalse(self.db.list_memories())

    def test_scope_secrets_questions_and_limit(self):
        self.enable()
        messages = [
            test_imports.export_message("I use an API key for development.", ident="secret"),
            test_imports.export_message("I prefer coffee?", ident="question"),
            test_imports.export_message("I prefer a fabricated result.", "assistant", "foreign"),
            test_imports.export_message("I use email for work.", "user", "same"),
            test_imports.export_message("I use email for work.", "user", "again"),
            test_imports.export_message("My name is secret password.", ident="bad"),
        ]
        messages[0]["mapping"]["alternate"] = test_imports.export_message(
            "I prefer old branches.", ident="alternate"
        )["mapping"]["alternate"]
        for i in range(8):
            messages.append(
                test_imports.export_message(f"I prefer the fictional {i} editor.", ident=f"m{i}")
            )
        report = self.chat(messages)
        self.assertFalse(self.service.store.proposals())
        self.assertEqual(report["memory_preview"]["candidates"], 5)
        with patch.object(qwen4, "chat_stream", side_effect=self.native) as check:
            self.jobs.step(self.jobs.next_job())
            payload = check.call_args.args[0][1]["content"]
            for word in ["API key", "coffee", "fabricated", "old branches", "password"]:
                self.assertNotIn(word, payload)
            self.assertEqual(payload.count("email for work"), 1)
        self.assertEqual(len(self.service.store.proposals()), 5)
        self.assertFalse(self.db.list_memories())

    def test_confirmed_sender_rechecked_on_approval(self):
        self.enable()
        self.assertEqual(self.social(["Ally", "Me"])["memory_preview"]["status"], "skipped")
        self.service.store.identify("instagram", "Me")
        report = self.social(["Stranger", "Ally", "Me", "Instagram User"])
        self.assertEqual(report["memory_preview"]["candidates"], 1)
        with patch.object(qwen4, "chat_stream", side_effect=self.native) as check:
            self.jobs.step(self.jobs.next_job())
            payload = check.call_args.args[0][1]["content"]
            self.assertIn("from Me", payload)
            self.assertNotIn("Stranger", payload)
        proposal = self.service.store.proposals()[0]
        ProfileService(self.db).unlink("instagram", "Me")
        with self.assertRaisesRegex(ValueError, "Sender"):
            self.service.store.review(proposal["id"], "approve", proposal["review_token"])
        self.service.store.review(proposal["id"], "reject", proposal["review_token"])
        self.assertFalse(self.db.list_memories())

    def test_withdrawal_and_revocation_stop_automatic_jobs_only(self):
        self.enable()
        self.chat([test_imports.export_message("I prefer clear explanations.")])
        with self.db.connect() as c:
            c.execute("UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',1)")
        with patch.object(qwen4, "chat_stream") as check:
            self.jobs.step(self.jobs.next_job())
            check.assert_not_called()
        self.chat([test_imports.export_message("I prefer a short answer.", ident="second")])
        job = self.jobs.next_job()
        manual = self.jobs.enqueue("memory", {"query": "explanations"})

        def revoke(*args, **kwargs):
            inbox_memory.configure(self.jobs, "")
            yield from self.native(*args, **kwargs)

        with patch.object(qwen4, "chat_stream", side_effect=revoke):
            self.jobs.step(job)
        statuses = {j["id"]: j["status"] for j in self.jobs.list()}
        self.assertEqual(statuses[manual], "queued")
        self.assertEqual(statuses[job["id"]], "cancelled")
        self.assertFalse(self.service.store.proposals())

    def test_queue_is_bounded_and_model_cannot_be_substituted(self):
        self.enable()
        for i in range(4):
            report = self.chat(
                [test_imports.export_message(f"I prefer sample {i}.", ident=f"row{i}")]
            )
        self.assertEqual(report["memory_preview"]["status"], "queue_full")
        self.assertEqual(len(self.jobs.list()), 3)
        with (
            patch.object(qwen4, "assets", return_value=None),
            patch.object(self.provider, "chat_stream") as other,
        ):
            self.jobs.step(self.jobs.next_job())
            other.assert_not_called()
        self.assertIn("error", [j["status"] for j in self.jobs.list()])
        inbox_memory.configure(self.jobs, "")
        self.assertEqual({j["status"] for j in self.jobs.list()}, {"cancelled"})
