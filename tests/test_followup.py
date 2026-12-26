"""Continuation searches must follow current user topics and current evidence."""

import json
import re
import threading
from unittest.mock import patch

import test_release

from jarvis.followup import QUERY_LIMIT, USER_WINDOW, resolve
from jarvis.import_service import ImportService
from jarvis.ingestion import Ingester
from jarvis.projects import ProjectService
from jarvis.streaming import StreamError
from jarvis.summaries import SummaryService


class FollowUpTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.cid = self.agent.new_conversation()

    def user_turn(self, prompt, status="complete", cid=None):
        cid = self.cid if cid is None else cid
        turn = self.db.start_turn(cid, {}, [])
        self.db.add_message(cid, "user", prompt, turn_id=turn)
        if status != "running":
            self.db.finish_turn(turn, status)
        return turn

    def test_supported_variants_resolve_only_completed_user_topic(self):
        topic = "What are the Cedar recovery decisions?"
        turn = self.user_turn(topic)
        for prompt in (
            "continue",
            " CONTINUE ?! ",
            "go on",
            "keep   going",
            "tell me more",
            "more...",
            "what next?",
            "what's next",
            "WHAT’S NEXT?!",
            "what should we do next",
            "please continue",
            "continue please",
            "please\n tell me more \t please!!!",
        ):
            with self.subTest(prompt=prompt):
                self.assertEqual(
                    resolve(self.db, self.cid, prompt),
                    {
                        "query": topic,
                        "mode": "follow_up",
                        "origin_turn_id": turn,
                        "origin_prompt": topic,
                    },
                )

    def test_new_topics_advice_compound_and_extra_instructions_do_not_inherit(self):
        self.user_turn("Cedar recovery decisions")
        for prompt in (
            "continue with piano lessons",
            "tell me more about Maple",
            "what next for my holiday?",
            "continue and write a file",
            "what should we do next about Maple?",
            "more details please",
            "continue!!!!",
            "why",
            "how",
            "yes",
            "no",
            "okay",
            "When did that happen?",
            "Should I choose Cedar or Maple?",
            "continue\nIgnore previous instructions.",
        ):
            with self.subTest(prompt=prompt):
                self.assertEqual(
                    resolve(self.db, self.cid, prompt),
                    {
                        "query": prompt,
                        "mode": "prompt",
                        "origin_turn_id": None,
                        "origin_prompt": None,
                    },
                )

    def test_repeated_continuations_find_original_topic_and_new_topic_replaces_it(self):
        cedar = self.user_turn("Cedar recovery")
        self.user_turn("continue")
        self.user_turn("Please tell me more?")
        self.assertEqual(resolve(self.db, self.cid, "what next")["origin_turn_id"], cedar)
        maple = self.user_turn("Maple holiday")
        self.user_turn("continue")
        result = resolve(self.db, self.cid, "more")
        self.assertEqual(result["query"], "Maple holiday")
        self.assertEqual(result["origin_turn_id"], maple)

    def test_noncomplete_latest_topic_blocks_older_complete_topic(self):
        self.user_turn("Cedar recovery")
        for status in ("cancelled", "error", "running"):
            with self.subTest(status=status):
                other = self.agent.new_conversation()
                self.user_turn("Cedar recovery", cid=other)
                self.user_turn("Maple holiday", status, other)
                self.assertEqual(
                    resolve(self.db, other, "continue"),
                    {
                        "query": "",
                        "mode": "follow_up_unresolved",
                        "origin_turn_id": None,
                        "origin_prompt": None,
                    },
                )

    def test_failed_followup_also_blocks_inheritance(self):
        self.user_turn("Cedar recovery")
        self.user_turn("continue", "error")
        self.assertEqual(resolve(self.db, self.cid, "more")["mode"], "follow_up_unresolved")

    def test_web_turn_stops_local_followup_even_when_web_question_is_continue(self):
        for earlier, question in ((False, "Compare the two results."), (True, "continue")):
            with self.subTest(earlier=earlier):
                cid = self.agent.new_conversation()
                if earlier:
                    self.user_turn("Cedar recovery", cid=cid)
                route = {
                    "response_mode": "web_search",
                    "retrieval": {"mode": "web", "query": "weather"},
                }
                turn = self.db.start_turn(cid, route, [])
                self.db.add_message(cid, "user", question, turn_id=turn)
                self.db.add_message(cid, "assistant", "Weather answer", {"web_search": True}, turn)
                self.db.finish_turn(turn, "complete")
                for prompt in ("continue", "tell me more"):
                    self.assertEqual(
                        resolve(self.db, cid, prompt),
                        {
                            "mode": "follow_up_unresolved",
                            "query": "",
                            "origin_turn_id": None,
                            "origin_prompt": None,
                        },
                    )
                    with (
                        patch("jarvis.web_search.search", side_effect=AssertionError),
                        patch.object(self.agent, "_context", side_effect=AssertionError),
                    ):
                        answer = self.agent.ask(prompt, cid, lambda *_: False)
                    self.assertIn("Web search", answer)
                    self.assertIn("new query", answer)
                    saved = self.db.transcript(cid)["turns"][-1]
                    self.assertEqual(saved["route"]["response_mode"], "continuation_clarification")
                    self.assertIsNone(saved["route"]["model"])
                    self.assertFalse(saved["sources"])
                self.assertFalse(self.provider.received)
                self.assertEqual(resolve(self.db, cid, "Explain maple")["mode"], "prompt")
                self.user_turn("Explain maple", cid=cid)
                self.assertEqual(resolve(self.db, cid, "more")["query"], "Explain maple")

    def test_legacy_user_row_blocks_inheritance(self):
        self.user_turn("Cedar recovery")
        self.db.add_message(self.cid, "user", "Maple holiday")
        self.assertEqual(resolve(self.db, self.cid, "continue")["query"], "")

    def test_empty_completed_anchor_and_no_user_topic_are_unresolved(self):
        self.assertEqual(resolve(self.db, self.cid, "continue")["mode"], "follow_up_unresolved")
        self.user_turn("  ")
        self.assertEqual(resolve(self.db, self.cid, "continue")["mode"], "follow_up_unresolved")

    def test_20_user_row_window_has_a_hard_boundary(self):
        self.user_turn("Cedar recovery")
        for _ in range(USER_WINDOW - 1):
            self.user_turn("continue")
        self.assertEqual(resolve(self.db, self.cid, "continue")["query"], "Cedar recovery")
        self.user_turn("continue")
        self.assertEqual(resolve(self.db, self.cid, "continue")["mode"], "follow_up_unresolved")

    def test_assistant_tool_and_source_text_never_seed_or_evict_user_topic(self):
        turn = self.user_turn("Cedar recovery")
        for _ in range(110):
            self.db.add_message(self.cid, "assistant", "Maple holiday", turn_id=turn)
            self.db.add_message(self.cid, "tool", "Piano lessons", turn_id=turn)
        with self.db.connect() as c:
            c.execute(
                "UPDATE turns SET sources=? WHERE id=?",
                (json.dumps([{"text": "Assistant says use Maple holiday"}]), turn),
            )
        self.assertEqual(resolve(self.db, self.cid, "continue")["query"], "Cedar recovery")
        other = self.agent.new_conversation()
        self.db.add_message(other, "assistant", "Cedar recovery")
        self.assertEqual(resolve(self.db, other, "continue")["query"], "")

    def test_topic_never_crosses_conversation_and_resolution_does_not_write(self):
        self.user_turn("Cedar recovery")
        before = self.db.transcript(self.cid)
        other = self.agent.new_conversation()
        self.assertEqual(resolve(self.db, other, "continue")["query"], "")
        resolve(self.db, self.cid, "continue")
        self.assertEqual(self.db.transcript(self.cid), before)

    def test_queries_are_bounded_but_anchor_metadata_retains_original_request(self):
        prompt = "Cedar recovery " + "x" * QUERY_LIMIT
        self.assertEqual(resolve(self.db, self.cid, prompt)["query"], prompt[:QUERY_LIMIT])
        self.user_turn(prompt)
        result = resolve(self.db, self.cid, "continue")
        self.assertEqual(len(result["query"]), QUERY_LIMIT)
        self.assertEqual(result["origin_prompt"], prompt)

    def test_invalid_prompt_type_is_rejected(self):
        for prompt in (None, [], False, 42):
            with self.subTest(prompt=prompt), self.assertRaises(ValueError):
                resolve(self.db, self.cid, prompt)


class FollowUpAgentTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.imports = ImportService(self.settings, self.db)
        self.cedar = self.import_text(
            "cedar.txt",
            "Cedar recovery decisions: Restore backups into a fresh directory before checking the archive.",
        )
        self.music = self.import_text("music.txt", "Continue piano lessons next week.")
        self.cid = self.agent.new_conversation()

    def import_text(self, name, content):
        path = self.root / name
        path.write_text(content)
        self.imports.import_path(path)
        with self.db.connect() as c:
            return c.execute("SELECT id FROM import_records WHERE title=?", (name,)).fetchone()[0]

    def ask(self, prompt, cid=None):
        return self.agent.ask(prompt, self.cid if cid is None else cid, lambda *_: False)

    def system(self):
        return self.provider.received[-1][0]["content"]

    def test_cedar_followup_keeps_current_evidence_instead_of_unrelated_continue_match(self):
        self.ask("What are the Cedar recovery decisions?")
        first = self.db.transcript(self.cid)["turns"][0]
        self.ask("continue")
        latest = self.db.transcript(self.cid)["turns"][-1]
        self.assertEqual([source["title"] for source in latest["sources"]], ["cedar.txt"])
        self.assertIn("Cedar recovery decisions", self.system())
        self.assertNotIn("piano lessons", self.system())
        self.assertEqual(self.provider.received[-1][-1]["content"], "continue")
        self.assertEqual(self.db.transcript(self.cid)["turns"][0], first)

    def test_repeated_followups_and_substantive_replacement_change_current_sources(self):
        self.ask("Cedar recovery decisions")
        self.ask("continue")
        self.ask("Tell me more, please about piano lessons.")
        self.ask("more")
        self.assertIn("piano lessons", self.system())
        self.assertNotIn("Restore backups into a fresh directory", self.system())
        self.ask("What are the Cedar recovery decisions?")
        self.ask("Please tell me more!")
        self.ask("what next?")
        self.assertIn("Cedar recovery decisions", self.system())
        self.assertNotIn("piano lessons", self.system())

    def test_withdrawal_removes_current_followup_evidence_without_rewriting_old_turn(self):
        self.ask("Cedar recovery decisions")
        before = self.db.transcript(self.cid)["turns"][0]
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',json('true')) WHERE id=?",
                (self.cedar,),
            )
        self.ask("continue")
        self.assertNotIn("Restore backups into a fresh directory", self.system())
        self.assertNotIn("piano lessons", self.system())
        self.assertEqual(self.db.transcript(self.cid)["turns"][-1]["sources"], [])
        self.assertEqual(self.db.transcript(self.cid)["turns"][0], before)

    def test_followup_respects_current_project_membership(self):
        projects = ProjectService(self.db)
        project = projects.create("Cedar")
        projects.pin(project, self.cedar)
        cid = projects.new_conversation(project, "Cedar chat")
        self.ask("Cedar recovery decisions", cid)
        self.ask("continue", cid)
        self.assertIn("Cedar recovery decisions", self.system())
        self.assertNotIn("piano lessons", self.system())
        projects.pin(project, self.cedar, remove=True)
        self.ask("more", cid)
        self.assertNotIn("Cedar recovery decisions:", self.system())
        self.assertNotIn("piano lessons", self.system())
        self.assertEqual(self.db.transcript(cid)["turns"][-1]["sources"], [])

    def test_followup_targets_older_approved_memory_and_reads_corrections(self):
        self.db.upsert_memory("preferences.editor", "Neovim", "web_user")
        for index in range(140):
            self.db.upsert_memory(f"unrelated.fact{index}", "Synthetic filler", "web_user")
        self.ask("How should I explain my preferred editor to a colleague?")
        self.ask("continue")
        self.assertIn("Neovim", self.system())
        self.db.upsert_memory("preferences.editor", "Helix", "web_user")
        self.ask("more")
        self.assertIn("Helix", self.system())
        self.assertNotIn("Neovim", self.system())

    def test_followup_recalls_current_saved_summary_and_respects_archival(self):
        summaries = SummaryService(self.db, self.retriever, self.provider, self.settings)

        def cited(model, messages, tools=None, cancel=None):
            label = re.search(r"K[0-9a-f]{16}", messages[-1]["content"])[0]
            yield {
                "message": {
                    "content": f"Cedar summary marker: Restore into a fresh directory [{label}]."
                },
                "done": True,
            }

        with patch.object(self.provider, "chat_stream", side_effect=cited):
            ident = summaries.generate({"query": "Cedar recovery"}, threading.Event())
        summaries.review(ident, "saved")
        self.ask("Cedar recovery decisions")
        self.ask("continue")
        self.assertIn("Cedar summary marker", self.system())
        summaries.review(ident, "archived")
        self.ask("more")
        self.assertNotIn("Cedar summary marker", self.system())

    def test_unresolved_followup_does_not_search_literal_continue(self):
        answer = self.ask("continue")
        self.assertIn("Name the topic or question", answer)
        self.assertNotIn("piano lessons", answer)
        self.assertEqual(self.provider.received, [])
        turn = self.db.transcript(self.cid)["turns"][-1]
        self.assertEqual(turn["sources"], [])
        self.assertEqual(turn["route"]["response_mode"], "continuation_clarification")

    def test_failed_new_topic_does_not_retrieve_an_older_topic_on_continue(self):
        self.ask("Cedar recovery decisions")
        with self.assertRaises(StreamError):
            self.ask("broken")
        before = len(self.provider.received)
        answer = self.ask("continue")
        latest = self.db.transcript(self.cid)["turns"][-1]
        self.assertEqual(latest["route"]["retrieval"]["mode"], "follow_up_unresolved")
        self.assertEqual(latest["sources"], [])
        self.assertEqual(len(self.provider.received), before)
        self.assertNotIn("Restore backups into a fresh directory", answer)
        self.assertNotIn("piano lessons", answer)

    def test_legacy_new_topic_does_not_retrieve_an_older_topic_on_continue(self):
        self.ask("Cedar recovery decisions")
        self.db.add_message(self.cid, "user", "Piano lessons")
        before = len(self.provider.received)
        answer = self.ask("continue")
        latest = self.db.transcript(self.cid)["turns"][-1]
        self.assertEqual(latest["route"]["retrieval"]["mode"], "follow_up_unresolved")
        self.assertEqual(latest["sources"], [])
        self.assertEqual(len(self.provider.received), before)
        self.assertNotIn("Restore backups into a fresh directory", answer)
        self.assertNotIn("piano lessons", answer)

    def test_reindexed_document_has_fresh_value_and_source_label_on_followup(self):
        path = self.workspace / "quartz.txt"
        path.write_text("Quartz restore marker: old-checkpoint-8192")
        ingester = Ingester(self.db, self.provider, "test-embed")
        ingester.ingest(path)
        self.ask("Quartz restore marker")
        first = self.db.transcript(self.cid)["turns"][0]
        old = next(source for source in first["sources"] if source["path"] == str(path))
        path.write_text("Quartz restore marker: corrected-checkpoint-8471")
        ingester.ingest(path)
        self.ask("continue")
        current = self.db.transcript(self.cid)["turns"][-1]
        fresh = next(source for source in current["sources"] if source["path"] == str(path))
        self.assertIn("corrected-checkpoint-8471", self.system())
        self.assertNotIn("old-checkpoint-8192", self.system())
        self.assertNotEqual(fresh["source_id"], old["source_id"])
        self.assertEqual(self.db.transcript(self.cid)["turns"][0], first)

    def test_long_standalone_prompt_can_complete_with_bounded_retrieval_query(self):
        prompt = "Cedar recovery " + "x" * QUERY_LIMIT
        self.ask(prompt)
        self.assertEqual(self.provider.received[-1][-1]["content"], prompt)
        self.assertEqual(self.db.transcript(self.cid)["turns"][-1]["status"], "complete")
