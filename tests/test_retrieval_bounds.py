"""Interactive search limits on synthetic inbox data only."""

import json
import sqlite3
from unittest.mock import patch

from test_library_paging import LibraryFixture

from jarvis.agent import prompt_conversation
from jarvis.identity import exclude_account
from jarvis.knowledge import lexical
from jarvis.ollama import OllamaClient
from jarvis.projects import ProjectService
from jarvis.retrieval import Retriever, SearchLimit, owner_question
from jarvis.semantic import store_embeddings
from jarvis.tool_evidence import prepare_search_result


class RetrievalLimitsTests(LibraryFixture):
    @patch("jarvis.knowledge.RANK_WINDOW", 2)
    def test_search_scope_and_visibility_are_applied_before_limiting(self):
        selected = self.record(1, author="Owner", kind="message", platform="chatgpt")
        self.record(
            2, author="Owner", kind="message", platform="chatgpt", metadata={"withdrawn": True}
        )
        self.record(
            3, author="Owner", kind="message", platform="chatgpt", metadata={"active_branch": False}
        )
        self.record(4)
        self.record(5)
        self.record(6)
        project = ProjectService(self.db)
        ident = project.create("Archive")
        project.pin(ident, selected)
        for scope in [{"project_id": ident}, {"platform": "chatgpt"}, {"author": "Owner"}]:
            [item] = self.retriever.search("Cedar", filters=scope, semantic=False)
            self.assertEqual(item["record_id"], selected)
            self.assertNotIn("search_limited", item)
        [item] = lexical(self.db, "Cedar", owner_only=True)
        self.assertEqual(item["record_id"], selected)

    @patch("jarvis.knowledge.RANK_WINDOW", 2)
    def test_dense_filter_preserves_rare_matches_and_reports_partial_ranking(self):
        target = self.record(1, content="Cedar raretarget")
        second = self.record(2, content="Cedar other")
        first = self.retriever.search("Cedar", semantic=False)
        self.assertEqual({hit["record_id"] for hit in first}, {target, second})
        self.assertFalse(any(hit.get("search_limited") for hit in first))
        third = self.record(3)
        hits = self.retriever.search("Cedar", semantic=False)
        self.assertEqual({hit["record_id"] for hit in hits}, {second, third})
        self.assertTrue(all(hit["search_limited"] for hit in hits))
        # A rare term on an earlier record still wins. An absent third term
        # forces OR fallback, distinct from the exact all-terms path.
        for query, limited in [("Cedar raretarget", False), ("Cedar raretarget missing", True)]:
            [item] = self.retriever.search(query, semantic=False)
            self.assertEqual(item["record_id"], target)
            self.assertEqual(item.get("search_limited", False), limited)
        encoded, supplied = prepare_search_result(
            json.dumps({"ok": True, "result": hits}), prompt_conversation
        )
        self.assertTrue(json.loads(encoded)["coverage"]["search_limited"])
        self.assertTrue(all(item["search_limited"] for item in supplied))
        system, _ = self.agent._context("Cedar", "test")
        self.assertIn("Library search is partial", system)

    @patch("jarvis.knowledge.RANK_WINDOW", 2)
    def test_recent_attachment_inventory_does_not_hide_message_in_a_dense_sample(self):
        target = self.record(1, kind="message", platform="instagram")
        for index, kind in enumerate(("attachment", "media", "file"), start=2):
            self.record(index, kind=kind, platform="files")
        [message] = self.retriever.search("Cedar", semantic=False)
        self.assertEqual(message["record_id"], target)
        self.assertTrue(message["search_limited"])
        files = self.retriever.search("Cedar", filters={"platform": "files"}, semantic=False)
        self.assertEqual(len(files), 2)
        self.assertTrue(all(hit["platform"] == "files" for hit in files))

    @patch("jarvis.knowledge.RANK_WINDOW", 2)
    def test_dense_text_pass_checks_origins_only_for_eligible_kinds(self):
        target = self.record(1, kind="message")
        hidden = self.record(2, kind="message")
        for i in range(3, 15):
            self.record(i, kind=("media", "attachment", "file")[i % 3])
        checked = []

        def visibility(connection):
            def allowed(ident):
                checked.append(ident)
                return ident != hidden

            connection.create_function("check_private_origin", 1, allowed)
            return "check_private_origin(r.id)"

        with patch("jarvis.knowledge.visible_origins_sql", side_effect=visibility):
            [result] = lexical(self.db, "Cedar")
            self.assertEqual(result["record_id"], target)
            self.assertEqual(set(checked), {target, hidden})
            # Explicit filtered searches for file records still work.
            self.assertTrue(lexical(self.db, "Cedar", filters={"platform": "github"}))

    def test_busy_and_deadline_keep_generation_alive_and_tools_report_failure(self):
        for i in range(1, 25):
            self.record(i)
        with patch("jarvis.retrieval.TEXT_SECONDS", 0):
            with self.assertRaises(SearchLimit):
                self.retriever.search("Cedar", semantic=False)
            result = self.execute("search_knowledge", {"query": "Cedar"})
            self.assertFalse(result["ok"])
            self.assertIn("inconclusive", result["error"])
            cid = self.agent.new_conversation()
            self.agent.ask("Cedar", cid, lambda *_: False)
            self.assertIn("Do not infer", self.provider.received[-1][0]["content"])
            self.assertEqual(self.db.transcript(cid)["turns"][0]["status"], "complete")
        self.assertTrue(self.retriever.search("Cedar", semantic=False))
        busy = sqlite3.OperationalError("busy")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
        with patch("jarvis.retrieval.lexical", side_effect=busy):
            with self.assertRaises(SearchLimit):
                self.retriever.search("Cedar")
        with patch("jarvis.retrieval.lexical", side_effect=sqlite3.OperationalError("unexpected")):
            with self.assertRaisesRegex(sqlite3.OperationalError, "unexpected"):
                self.retriever.search("Cedar")

    def test_semantic_limit_preserves_lexical_results_and_provider_timeout(self):
        self.record(1)
        with self.db.connect() as c:
            chunks = c.execute("SELECT id,text FROM chunks").fetchall()
        store_embeddings(self.db, "test-embed", chunks, [[1.0, 0.0]])
        provider = OllamaClient("http://unused", timeout=300)
        retriever = Retriever(self.db, provider, "test-embed")
        with patch.object(OllamaClient, "embed", autospec=True, return_value=[[1.0, 0.0]]) as embed:
            [hit] = retriever.search("Cedar")
            self.assertEqual(hit["match"], "hybrid")
            self.assertLessEqual(embed.call_args.args[0].timeout, 2)
            self.assertEqual(provider.timeout, 300)
        with patch("jarvis.retrieval.SEMANTIC_SECONDS", 0):
            [hit] = retriever.search("Cedar")
            self.assertEqual(hit["match"], "lexical")
            self.assertTrue(hit["search_limited"])
            with self.assertRaises(SearchLimit):
                retriever.search("RareNotFound")

    def test_greetings_skip_unsolicited_inbox_context_only(self):
        self.record(1, content="hello there")
        with patch.object(self.retriever, "search", wraps=self.retriever.search) as search:
            for greeting in ("Hello!", "Hey Jarvis", "Thanks."):
                self.agent._context(greeting, "test")
            search.assert_not_called()
            _, sources = self.agent._context("Hello there", "test")
            self.assertTrue(sources)
            self.assertTrue(self.retriever.search("hello", semantic=False))

    def test_one_snapshot_for_sources_and_attribution(self):
        self.record(1, kind="message")
        self.record(2, kind="message")
        with patch.object(self.db, "connect", wraps=self.db.connect) as connect:
            hits = self.retriever.search("Cedar")
            self.assertTrue(all(item["context"] and item["conversation"] for item in hits))
            connect.assert_called_once_with()

    def test_owner_questions_filter_before_ranking_and_exclude_other_speakers(self):
        topic = "Fernlight"
        question = "What did I say about Fernlight on Instagram?"
        owner = self.record(1, kind="message", platform="instagram", author="River", content=topic)
        for i in range(2, 18):
            self.record(
                i,
                kind="message",
                platform="instagram",
                author="Brook",
                content="Instagram say Fernlight",
            )
        other = self.record(
            18,
            kind="message",
            platform="chatgpt",
            author="River",
            content="Instagram say Fernlight",
        )
        self.assertEqual(self.retriever.search(question), [])
        self.store.identify("instagram", "River")
        with patch("jarvis.retrieval.semantic_search", side_effect=AssertionError("broad search")):
            for prompt in (question, "What did I write in my Instagram messages about Fernlight?"):
                [hit] = self.retriever.search(prompt, limit=1)
                self.assertEqual(hit["record_id"], owner)
                self.assertTrue(hit["author_is_self"])
                self.assertFalse(hit.get("context"))
            self.assertEqual(self.retriever.search(question, filters={"platform": "chatgpt"}), [])
            [hit] = self.retriever.search("What did I ask ChatGPT about Fernlight?")
            self.assertEqual(hit["record_id"], other)
        with self.db.connect() as c:
            exclude_account(c, "instagram", "River")
        self.assertEqual(self.retriever.search(question), [])
        self.assertIsNone(owner_question("What did River say about Fernlight on Instagram?"))
        self.assertIsNone(owner_question("What did I say about X? What did River say?"))
        self.assertIsNone(owner_question("What did I say in chatgpt about X on Instagram?"))
        self.assertEqual(owner_question("What did I say about Instagram?"), ("Instagram", ""))

    def test_owner_questions_cannot_fall_back_to_project_or_assistant_messages(self):
        outside = self.record(1, platform="chatgpt", kind="message", content="Fernlight")
        reply = self.record(2, platform="chatgpt", kind="message", content="Fernlight assistant")
        unrelated = self.record(3, platform="chatgpt", kind="message", content="Unrelated")
        with self.db.connect() as c:
            c.execute("UPDATE import_records SET role='assistant' WHERE id=?", (reply,))
        projects = ProjectService(self.db)
        project = projects.create("Kitchen")
        projects.pin(project, reply)
        projects.pin(project, unrelated)
        question = "What did I ask about Fernlight?"
        self.assertEqual(self.retriever.search(question, filters={"project_id": project}), [])
        [hit] = self.retriever.search(question)
        self.assertEqual(hit["record_id"], outside)
        self.assertEqual(
            self.retriever.search("", owner_only=True, filters={"platform": "chatgpt"}), []
        )
        self.assertFalse(
            self.execute("search_knowledge", {"query": "Fernlight", "owner_only": 1})["ok"]
        )
        [hit] = self.execute("search_knowledge", {"query": "Fernlight", "owner_only": True})[
            "result"
        ]
        self.assertEqual(hit["record_id"], outside)

    def test_self_recall_tool_cannot_widen_speaker_or_platform(self):
        owner = self.record(
            1, kind="message", platform="instagram", author="River", content="Fernlight bridge"
        )
        self.record(
            2, kind="message", platform="instagram", author="Brook", content="Fernlight hidden-peer"
        )
        self.record(
            3,
            kind="message",
            platform="chatgpt",
            author="River",
            content="Fernlight wrong-platform",
        )

        self.store.identify("instagram", "River")

        def stream(model, messages, tools, cancel):
            self.assertIn("owner-attributed messages on instagram", messages[0]["content"])
            if messages[-1]["role"] == "user":
                call = {
                    "function": {
                        "name": "search_knowledge",
                        "arguments": {"query": "Fernlight", "owner_only": False},
                    }
                }
                yield {"message": {"tool_calls": [call]}, "done": True}
            else:
                (item,) = json.loads(messages[-1]["content"])["result"]
                self.assertEqual(item["record_id"], owner)
                for text in ("hidden-peer", "wrong-platform"):
                    self.assertNotIn(text, json.dumps(messages))
                yield {"message": {"content": "Done"}, "done": True}

        with patch.object(self.provider, "chat_stream", side_effect=stream):
            self.agent.ask(
                "What did I say about Fernlight on Instagram?",
                self.agent.new_conversation(),
                lambda *_: False,
            )

    def test_explicit_read_tool_skips_automatic_command_text_search(self):
        with patch.object(
            self.retriever, "search", side_effect=AssertionError("unrequested lookup")
        ):
            self.agent.ask(
                "Please use `list_files`.", self.agent.new_conversation(), lambda *_: False
            )
