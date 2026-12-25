"""Discovery cannot approve memories or publish a paused, retired or foreign batch."""

import fcntl
import json
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_imports
import test_release

from jarvis import model_controls, qwen4
from jarvis.background import BackgroundJobs
from jarvis.health import snapshot
from jarvis.import_service import ImportService
from jarvis.importers.formats import Record
from jarvis.knowledge import named_selection
from jarvis.memory_discovery import own_text
from jarvis.search_query import expression
from jarvis.warm_runner import WarmSlot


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

    def native_slot(self, window=65536):
        ceiling = max(window, 131072)
        self.agent.settings = replace(self.settings, auto_route=True)
        model_controls.save_policy(self.db, "qwen4_abliterated")
        model_controls.save_token_budget(self.db, ceiling, 32768, native=True)
        self.jobs = BackgroundJobs(self.agent)
        self.enterContext(
            patch(
                "jarvis.warm_runner.memory_snapshot",
                return_value={"total_gib": 46, "available_gib": 40},
            )
        )
        self.agent.warm = WarmSlot(self.db.path)
        self.addCleanup(self.agent.warm.drop)
        turn = qwen4.ModelTurn(
            threading.Event(),
            context=ceiling,
            response_tokens=32768,
            timeout=1800,
            model=qwen4.ABLITERATED_MODEL,
        )
        turn.adaptive_timeout = True
        turn.window, turn.cpu = window, False
        turn.process = Mock()
        turn.process.poll.return_value = None
        turn.clear_prompt = Mock(return_value=True)
        self.assertTrue(self.agent.warm.park(27, turn))
        return turn

    def test_manual_discovery_reuses_private_slot_even_when_ollama_offline(self):
        turn = self.native_slot()
        ident = self.jobs.enqueue("memory", {"filters": {"platform": "chatgpt"}}, {"limit": 1})

        def native(messages):
            self.assertEqual(turn.clear_prompt.call_count, 1)
            self.assertEqual((turn.context, turn.response_tokens, turn.timeout), (16384, 1536, 180))
            self.assertTrue(turn.fit_reply)
            self.assertFalse(turn.adaptive_timeout)
            self.assertNotIn("Fake", messages[-1]["content"])
            self.jobs.stop_event.set()  # Exercise exactly one lock-protected scheduler step.
            yield from self.response(turn.model, messages)

        with (
            patch.object(self.jobs, "enough_memory", return_value=True),
            patch.object(self.provider, "models", side_effect=OSError("offline")) as inventory,
            patch.object(self.provider, "chat_stream") as external,
            patch.object(turn, "chat_stream", side_effect=native) as request,
            patch("jarvis.background.release_idle") as release,
            patch("jarvis.background.new_qwen_turn") as launch,
            patch.object(self.jobs, "next_job", side_effect=[self.job(ident)]),
        ):
            self.jobs._run()
        request.assert_called_once()
        inventory.assert_not_called()
        external.assert_not_called()
        release.assert_not_called()
        launch.assert_not_called()
        self.assertEqual(turn.clear_prompt.call_count, 2)
        self.assertIs(self.agent.warm.turn, turn)
        self.assertIsNone(self.agent.warm.conversation)
        self.assertEqual((turn.context, turn.response_tokens, turn.timeout), (131072, 32768, 1800))
        self.assertFalse(turn.fit_reply)
        self.assertTrue(turn.adaptive_timeout)
        self.assertEqual(self.job(ident)["progress"]["model"], qwen4.ABLITERATED_MODEL)
        self.assertEqual(len(self.imports.store.proposals()), 1)
        self.assertEqual(self.db.list_memories(), [])

    def test_manual_draft_releases_a_large_chat_before_loading_its_own_window(self):
        large = self.native_slot(262144)
        closed = Mock()
        large.resources.callback(closed)
        draft = qwen4.ModelTurn(
            threading.Event(),
            context=262144,
            response_tokens=32768,
            timeout=1800,
            model=large.model,
        )

        def launch(*args, **kwargs):
            closed.assert_called_once_with()
            self.assertIsNone(self.agent.warm.snapshot())
            return draft

        def generate(messages):
            self.assertEqual(draft.context, 16384)
            self.assertEqual(draft.response_tokens, 1536)
            yield {"message": {"content": "ok"}, "done": True}

        with (
            patch("jarvis.background.new_qwen_turn", side_effect=launch) as load,
            patch.object(draft, "chat_stream", side_effect=generate),
            patch.object(draft, "clear_prompt", return_value=False),
        ):
            reply = list(self.jobs._draft_stream(large.model, [], cancel=threading.Event()))
        self.assertEqual(reply[0]["message"]["content"], "ok")
        self.assertIsNone(self.agent.warm.snapshot())
        large.clear_prompt.assert_not_called()
        load.assert_called_once()

    def test_manual_discovery_never_uses_or_evicts_chat_adapter(self):
        turn = self.native_slot()
        turn.adapter = SimpleNamespace(id="private")
        ident = self.jobs.enqueue("memory", {"filters": {"platform": "chatgpt"}}, {"limit": 1})
        with (
            patch.object(turn, "chat_stream") as native,
            patch("jarvis.background.new_qwen_turn") as launch,
            patch("jarvis.background.release_idle") as release,
        ):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "error")
        self.assertIs(self.agent.warm.turn, turn)
        self.assertFalse(self.imports.store.proposals())
        native.assert_not_called()
        launch.assert_not_called()
        release.assert_not_called()
        turn.clear_prompt.assert_not_called()

    def test_empty_manual_scan_does_not_touch_chat_or_request_generation(self):
        turn = self.native_slot()
        ident = self.jobs.enqueue("memory", {"filters": {"platform": "instagram"}}, {"limit": 1})
        with (
            patch.object(turn, "chat_stream") as native,
            patch("jarvis.background.release_idle") as release,
            patch("jarvis.background.new_qwen_turn") as launch,
        ):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "complete")
        self.assertIs(self.agent.warm.turn, turn)
        native.assert_not_called()
        launch.assert_not_called()
        release.assert_not_called()
        turn.clear_prompt.assert_not_called()

    def test_native_cancellation_discards_draft_and_never_reparks_evidence(self):
        turn = self.native_slot()
        ident = self.jobs.enqueue("memory", {"filters": {"platform": "chatgpt"}}, {"limit": 1})
        closed = Mock()
        turn.resources.callback(closed)

        def stop(messages):
            self.jobs.control(ident, "cancel")
            yield from self.response(turn.model, messages)

        with patch.object(turn, "chat_stream", side_effect=stop):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "cancelled")
        self.assertFalse(self.agent.warm.snapshot())
        closed.assert_called_once()
        self.assertFalse(self.imports.store.proposals())
        self.assertNotIn("cursor", self.job(ident)["progress"])

    def test_private_draft_closes_on_failed_prompt_reset_without_retry(self):
        turn = self.native_slot()
        closed = Mock()
        turn.resources.callback(closed)
        turn.clear_prompt.return_value = False
        ident = self.jobs.enqueue("memory", {"filters": {"platform": "chatgpt"}}, {"limit": 1})
        with (
            patch.object(turn, "chat_stream") as native,
            patch("jarvis.background.new_qwen_turn") as launch,
        ):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "error")
        self.assertFalse(self.agent.warm.snapshot())
        closed.assert_called_once()
        native.assert_not_called()
        launch.assert_not_called()
        self.assertFalse(self.imports.store.proposals())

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
