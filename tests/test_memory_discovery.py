"""Discovery cannot approve memories or publish a paused, retired or foreign batch."""

import fcntl
import json
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import test_imports
import test_release

from jarvis.background import BackgroundJobs
from jarvis.health import snapshot
from jarvis.import_service import ImportService
from jarvis.importers.formats import Record
from jarvis.knowledge import named_selection
from jarvis.memory_discovery import own_text
from jarvis.search_query import expression


class DiscoveryTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.imports = ImportService(self.settings, self.db)
        path = self.root / "conversations.json"
        path.write_text(
            json.dumps(
                [
                    test_imports.export_message("I prefer Neovim for editing code.", "user", "one"),
                    test_imports.export_message("I prefer Emacs for editing code.", "user", "two"),
                    test_imports.export_message(
                        "I prefer Fake for editing code.", "assistant", "other"
                    ),
                ]
            )
        )
        self.imports.import_path(path)
        self.jobs = BackgroundJobs(self.agent)

    def job(self, ident):
        return next(row for row in self.jobs.list() if row["id"] == ident)

    def response(self, model, messages, tools=None, cancel=None):
        rows = json.loads(messages[-1]["content"])
        proposals = [
            {
                "record_id": row["record_id"],
                "key": "preferences.editor",
                "value": "Neovim" if "Neovim" in row["text"] else "Emacs",
                "quote": row["text"],
            }
            for row in rows
        ]
        yield {"message": {"content": json.dumps({"proposals": proposals})}, "done": True}

    def step(self, ident, response=None):
        with patch.object(self.provider, "chat_stream", side_effect=response or self.response):
            self.jobs.step(self.job(ident))

    def test_bounded_self_messages_only_review_conflicts_and_dedup(self):
        ident = self.jobs.enqueue(
            "memory", {"filters": {"platform": "chatgpt"}}, {"limit": 2, "batch": 1}
        )
        self.step(ident)
        self.assertEqual(self.job(ident)["progress"]["completed"], 1)
        self.assertEqual(self.db.list_memories(), [])
        self.jobs = BackgroundJobs(self.agent)  # persistent keyset cursor survives a new worker
        self.step(ident)
        self.assertEqual(self.job(ident)["status"], "complete")
        self.assertEqual(self.job(ident)["progress"]["proposals_created"], 2)
        proposals = self.imports.store.proposals()
        self.assertEqual({p["value"] for p in proposals}, {"Emacs", "Neovim"})
        self.assertTrue(
            all(p["alternatives"] and p["method"] == "model_discovery" for p in proposals)
        )
        ident2 = self.jobs.enqueue(
            "memory", {"filters": {"platform": "chatgpt"}}, {"limit": 2, "batch": 2}
        )
        self.step(ident2)
        self.assertEqual(self.job(ident2)["progress"]["proposals_created"], 0)
        self.assertEqual(len(self.imports.store.proposals()), 2)
        chosen = proposals[0]
        self.imports.store.review(chosen["id"], "approve", chosen["review_token"])
        self.assertEqual(self.db.list_memories()[0]["value"], chosen["value"])

    def test_exhausted_scope_preserves_last_model_after_empty_final_batch(self):
        ident = self.jobs.enqueue(
            "memory", {"filters": {"platform": "chatgpt"}}, {"limit": 10, "batch": 2}
        )
        self.step(ident)
        first = self.job(ident)
        self.assertEqual(first["progress"]["completed"], 2)
        self.assertTrue(first["progress"]["model"])
        self.jobs = BackgroundJobs(self.agent)
        self.step(ident)
        final = self.job(ident)
        self.assertEqual(final["status"], "complete")
        self.assertEqual(final["progress"]["completed"], 2)
        self.assertEqual(final["progress"]["model"], first["progress"]["model"])
        self.assertEqual(final["progress"]["proposals_created"], 2)
        self.assertEqual(self.db.list_memories(), [])

    def test_pause_cancel_after_provider_and_before_commit_preserve_cursor(self):
        for action in ["pause", "cancel"]:
            ident = self.jobs.enqueue("memory", {"filters": {"platform": "chatgpt"}}, {"limit": 1})
            publish = self.jobs.discovery.publish

            def interrupted(*args):
                self.jobs.control(ident, action)
                return publish(*args)

            with patch.object(self.jobs.discovery, "publish", side_effect=interrupted):
                self.step(ident)
            self.assertEqual(
                self.job(ident)["status"], {"pause": "paused", "cancel": "cancelled"}[action]
            )
            self.assertNotIn("cursor", self.job(ident)["progress"])
            self.assertEqual(self.imports.store.proposals(), [])
            if action == "pause":
                self.jobs.control(ident, "resume")
                self.step(ident)
                self.assertEqual(self.job(ident)["status"], "complete")
                proposal = self.imports.store.proposals()[0]
                with self.db.connect() as c:
                    c.execute("DELETE FROM memory_proposals WHERE id=?", (proposal["id"],))

    def test_invalid_json_and_incomplete_stream_retry_without_checkpoint(self):
        ident = self.jobs.enqueue("memory", {"filters": {"platform": "chatgpt"}}, {"limit": 1})
        for response in [
            lambda *a, **k: iter([{"message": {"content": "not JSON"}, "done": True}]),
            lambda *a, **k: iter([{"message": {"content": '{"proposals":[]}'}}]),
        ]:
            self.step(ident, response)
            self.assertEqual(self.job(ident)["status"], "error")
            self.assertNotIn("cursor", self.job(ident)["progress"])
            self.assertEqual(self.imports.store.proposals(), [])
            self.jobs.control(ident, "retry")
        self.step(ident)
        self.assertEqual(self.job(ident)["status"], "complete")

    def test_foreign_fabricated_quotes_tool_keys_and_secrets_rejected(self):
        def bad(model, messages, **kwargs):
            row = json.loads(messages[-1]["content"])[0]
            base = {
                "record_id": row["record_id"],
                "key": "preferences.editor",
                "value": "Neovim",
                "quote": row["text"],
            }
            proposals = [
                {**base, "record_id": "other"},
                {**base, "quote": "I live on Jupiter."},
                {**base, "key": "permissions.allow_all"},
                {**base, "value": "my password: unsafe"},
                base,
            ]
            yield {"message": {"content": json.dumps({"proposals": proposals})}, "done": True}

        ident = self.jobs.enqueue("memory", {"filters": {"platform": "chatgpt"}}, {"limit": 1})
        self.step(ident, bad)
        self.assertEqual(self.job(ident)["progress"]["suggestions_rejected"], 4)
        self.assertEqual(len(self.imports.store.proposals()), 1)
        self.assertEqual(self.db.list_memories(), [])

    def test_source_withdrawal_between_extraction_and_publication(self):
        def retired(model, messages, **kwargs):
            row = json.loads(messages[-1]["content"])[0]
            result = list(self.response(model, messages, **kwargs))
            with self.db.connect() as c:
                c.execute(
                    "UPDATE import_records SET metadata=? WHERE id=?",
                    ('{"withdrawn":true}', row["record_id"]),
                )
            yield from result

        ident = self.jobs.enqueue("memory", {"filters": {"platform": "chatgpt"}}, {"limit": 1})
        self.step(ident, retired)
        self.assertEqual(self.imports.store.proposals(), [])
        self.assertEqual(self.job(ident)["progress"]["suggestions_rejected"], 1)

    def test_shutdown_during_model_request_pauses_and_resumes_without_publication(self):
        ident = self.jobs.enqueue("memory", {"filters": {"platform": "chatgpt"}}, {"limit": 1})

        def stopped(model, messages, **kwargs):
            self.jobs.stop_event.set()
            self.jobs.cancel.set()
            yield from self.response(model, messages, **kwargs)

        self.step(ident, stopped)
        self.assertEqual(self.job(ident)["status"], "paused")
        self.assertIn("Interrupted", self.job(ident)["error"])
        self.assertNotIn("cursor", self.job(ident)["progress"])
        self.assertEqual(self.imports.store.proposals(), [])
        self.jobs = BackgroundJobs(self.agent)
        self.jobs.control(ident, "resume")
        self.step(ident)
        self.assertEqual(self.job(ident)["status"], "complete")
        self.assertEqual(len(self.imports.store.proposals()), 1)

    def test_identity_unlink_blocks_publication_and_documents_are_ineligible(self):
        path = self.root / "instagram.json"
        path.write_text(
            json.dumps(
                {
                    "thread_path": "one",
                    "messages": [
                        {
                            "sender_name": "Robin",
                            "timestamp_ms": 1000,
                            "content": "I prefer Neovim for editing code.",
                        }
                    ],
                }
            )
        )
        self.imports.import_path(path)
        scope = {"filters": {"platform": "instagram"}}
        ident = self.jobs.enqueue("memory", scope, {"limit": 1})
        self.step(ident)
        self.assertEqual(self.job(ident)["progress"]["completed"], 0)
        self.imports.store.identify("instagram", "Robin")
        ident = self.jobs.enqueue("memory", scope, {"limit": 1})

        def unlinked(model, messages, **kwargs):
            result = list(self.response(model, messages, **kwargs))
            with self.db.connect() as c:
                c.execute("DELETE FROM import_identities")
            yield from result

        self.step(ident, unlinked)
        self.assertEqual(self.imports.store.proposals(), [])
        self.assertEqual(self.job(ident)["progress"]["suggestions_rejected"], 1)

    def test_scope_limits_and_quoted_code_filtering(self):
        for scope, options in [
            ({}, {}),
            ({"filters": {"platform": "chatgpt"}}, {"limit": 501}),
            ({"filters": {"platform": "chatgpt"}}, {"batch": 3}),
            ({"filters": []}, {}),
        ]:
            with self.assertRaises(ValueError):
                self.jobs.enqueue("memory", scope, options)
        self.assertEqual(
            own_text(
                "> My name is Other\n```\nI prefer Fake\n```\n    I prefer Fake\nI prefer Neovim."
            ),
            "I prefer Neovim.",
        )
        self.jobs.discovery.settings = replace(self.settings, context_chars=6000)
        rows = [{"id": "one", "content": "I prefer Neovim.\n" * 500}]
        with patch.object(
            self.provider,
            "chat_stream",
            return_value=iter([{"message": {"content": '{"proposals":[]}'}, "done": True}]),
        ) as stream:
            self.jobs.discovery.extract(rows, threading.Event())
        self.assertLess(len(json.dumps(stream.call_args.args[1])), 6000)


class ReliabilityTests(test_release.Fixture):
    def test_recovery_retains_original_records_and_waits_for_import_lock(self):
        service = ImportService(self.settings, self.db)
        path = self.root / "notes.txt"
        path.write_text("Cedar recovery evidence")
        batch = service.import_path(path)
        with self.db.connect() as c:
            c.execute("UPDATE imports SET status='processing'")
        with (service.root / "import.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(service.recover_interrupted(), 0)
        self.assertEqual(service.recover_interrupted(), 1)
        self.assertEqual(service.store.batch(batch["id"])["status"], "interrupted")
        self.assertTrue(service.import_path(path)["duplicate"])
        self.assertEqual(service.store.summary()["records"], 1)
        self.assertEqual(service.retry(batch["id"])["report"]["new_records"], 0)
        self.assertEqual(service.store.summary()["records"], 1)

    def test_health_storage_warnings_and_recovery_are_read_only(self):
        imports = ImportService(self.settings, self.db)
        jobs = BackgroundJobs(self.agent)
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO imports VALUES ('one','notes','unused',0,'interrupted','{}','then','then')"
            )
        with patch(
            "jarvis.health.shutil.disk_usage", return_value=SimpleNamespace(free=100, total=1000)
        ):
            health = snapshot(SimpleNamespace(background=jobs))
        self.assertEqual(health["recovery"]["interrupted_imports"], 1)
        self.assertTrue(any("5 GiB" in warning for warning in health["warnings"]))
        self.assertTrue(any("retried" in warning for warning in health["warnings"]))
        self.assertEqual(imports.store.batch("one")["status"], "interrupted")

    def test_question_framing_preserves_named_people_and_topic(self):
        self.assertEqual(
            expression("What does the exported message say about Neovim terminal?"),
            '"Neovim" OR "terminal"',
        )
        self.assertIn('"Alice"', expression("What did Alice say about Neovim?"))
        self.assertIn('"message"', expression("message queue debugging"))

    def test_explicit_repository_lookup_excludes_other_repository_evidence(self):
        records = [
            {"platform": "github", "kind": "repository", "title": "Cedar-Notes"},
            {"platform": "github", "kind": "repository", "title": "Maple-Tools"},
        ]
        self.assertEqual(
            named_selection(records, "What is my Cedar-Notes repository for?"), records[:1]
        )
        self.assertEqual(
            named_selection(records, "Compare Cedar-Notes and Maple-Tools repositories"), records
        )
        self.assertEqual(named_selection(records, "Find useful repositories"), records)
        self.assertEqual(
            named_selection(records, "What is my Cedar-Notes-Extra repository for?"), records
        )

    def test_repository_scope_survives_hybrid_semantic_ranking(self):
        service = ImportService(self.settings, self.db)
        with self.db.connect() as connection:
            connection.execute(
                "INSERT INTO imports VALUES ('repos','repos','unused',0,'complete','{}','then','then')"
            )
        records = [
            Record(
                "github",
                "repository",
                name,
                "",
                name,
                "Robin",
                "owner",
                None,
                name + " repository " + description,
                name,
            )
            for name, description in [
                ("Cedar-Notes", "local notes application"),
                ("Maple-Tools", "network utilities"),
            ]
        ]
        service._commit("repos", [(record, "repos") for record in records], 1, [], [])
        sources = self.retriever.search("Maple-Tools", semantic=False, include_context=False)
        unrelated = {**sources[0], "semantic_score": 1.0}
        with patch("jarvis.retrieval.semantic_search", return_value=[unrelated]):
            results = self.retriever.search("What is my Cedar-Notes repository for?")
        self.assertTrue(results)
        self.assertEqual({row["record_id"] for row in results}, {records[0].id})
