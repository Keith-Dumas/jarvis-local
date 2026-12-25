"""Nothing in these tests depends on personal files or a running model."""

import json
from unittest.mock import patch

import test_imports
import test_release

from jarvis import inbox_lookup
from jarvis.import_service import ImportService
from jarvis.inbox_organizer import InboxOrganizer
from jarvis.tools import ToolExecutor


class InboxLookupTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.inbox = self.settings.inbox
        self.inbox.mkdir(exist_ok=True)
        self.service = ImportService(self.settings, self.db)
        self.tools = self.agent.tools = ToolExecutor(
            self.workspace, self.db, self.retriever, inbox=InboxOrganizer(self.service)
        )
        self.cid = self.agent.new_conversation()
        self.write_chat(self.inbox, "Foxtail client", "Foxtail robot", "inside")
        sibling = self.inbox.with_name(self.inbox.name + "-other")
        sibling.mkdir()
        self.write_chat(sibling, "Foxtail outside", "Foxtail noise", "other")

    def write_chat(self, directory, user, reply, tag):
        first = test_imports.export_message(user, "user", tag + "u")
        second = test_imports.export_message(reply, "assistant", tag + "a")
        first["id"] = tag
        first["mapping"].update(second["mapping"])
        first["current_node"] = tag + "a"
        first["mapping"][tag + "a"]["parent"] = tag + "u"
        path = directory / "conversations.json"
        path.write_text(json.dumps([first]))
        self.assertEqual(self.service.import_path(path)["status"], "complete")

    def search(self, **options):
        return inbox_lookup.lookup(self.db, self.inbox, "Foxtail", **options)

    def test_filters_and_current_receipts(self):
        results = self.search()
        self.assertEqual(len(results), 2)
        self.assertFalse(self.search(platform="instagram"))
        owner = self.search(platform="chatgpt", owner_only=True)
        self.assertEqual(len(owner), 1)
        self.assertIs(owner[0]["author_is_self"], True)
        self.assertIn("Foxtail client", owner[0]["text"])
        self.assertNotIn("path", inbox_lookup.preview(results)[0])
        self.assertFalse(self.provider.embedding_calls)
        self.assertNotIn("outside", json.dumps(results))

    def test_lookup_does_not_reopen_archives(self):
        (self.inbox / "conversations.json").unlink()
        self.assertEqual(len(self.search()), 2)

    def test_question_only_uses_current_selection(self):
        self.db.add_message(self.cid, "user", "Unrelated prior turn")
        self.db.add_message(self.cid, "assistant", "SecretOldReply")
        label = self.search(owner_only=True)[0]["source_id"]
        text = f"/inbox chatgpt all {label}: Foxtail\nWho wrote this?"
        with (
            patch.object(self.retriever, "search", side_effect=AssertionError),
            patch.object(self.provider, "chat_stream", wraps=self.provider.chat_stream) as chat,
        ):
            self.agent.ask(text, self.cid, lambda *_: False)
            self.assertFalse(chat.call_args.args[2])
        prompt = json.dumps(self.provider.received[-1])
        for needle in ("Who wrote this?", label, "Foxtail client"):
            self.assertIn(needle, prompt)
        for absent in ("Foxtail robot", "Foxtail outside", "SecretOldReply"):
            self.assertNotIn(absent, prompt)
        sources = self.db.transcript(self.cid)["turns"][-1]["sources"]
        self.assertEqual([s["source_id"] for s in sources], [label])

    def test_mine_cannot_pin_a_bot_or_broaden_on_empty_results(self):
        label = next(hit["source_id"] for hit in self.search() if not hit["author_is_self"])
        for prefix in (
            f"all mine {label}",
            "instagram all matches",
            "chatgpt all K0000000000000000",
            "invalid all matches",
        ):
            with self.assertRaises(ValueError):
                self.agent.ask("/inbox " + prefix + ": Foxtail\nWho?", self.cid, lambda *_: False)
        self.assertEqual(self.provider.received, [])
        with self.assertRaises(ValueError):
            inbox_lookup.resolve(self.agent, "/inbox all all matches: Foxtail\nWho?", {"id": "p"})

    def test_invalid_terms(self):
        for query in ("", "and my", "a\nb", "x" * 181):
            with self.assertRaises(ValueError):
                inbox_lookup.lookup(self.db, self.inbox, query)

    def test_model_tool_filters_and_audit(self):
        result = self.tools.execute(
            "inbox_search",
            {"query": "Foxtail", "owner_only": False},
            lambda *_: False,
            knowledge_filters={"owner_only": True, "platform": "chatgpt"},
        )
        parsed = json.loads(result)
        self.assertTrue(parsed["ok"], parsed)
        self.assertEqual(len(parsed["result"]), 1)
        self.assertIn("Foxtail client", result)
        self.assertNotIn("Foxtail robot", result)
        for scope in ({"platform": "instagram"}, {"project_id": "a" * 32}):
            r = json.loads(
                self.tools.execute(
                    "inbox_search",
                    {"query": "Foxtail", "platform": "chatgpt"},
                    lambda *_: False,
                    knowledge_filters=scope,
                )
            )
            self.assertFalse(r["ok"])

    def test_strip_only_generated_header_and_preserve_original(self):
        hit = self.search(owner_only=True)[0]
        self.assertEqual(inbox_lookup.preview([hit])[0]["text"], "Foxtail client")
        self.assertTrue(hit["text"].startswith("Title:"))
        hit["text"] = "Title: my own title\n\nFoxtail client"
        self.assertEqual(inbox_lookup.message_body(hit), hit["text"])

    def test_limited_search_is_marked_after_sender_filters(self):
        with patch("jarvis.knowledge.RANK_WINDOW", 1):
            self.assertTrue(self.search()[0]["search_limited"])
            self.assertFalse(
                self.search(platform="chatgpt", owner_only=True)[0].get("search_limited")
            )

    def test_match_is_renewed_for_a_follow_up(self):
        self.agent.ask(
            "/inbox chatgpt mine matches: Foxtail\nWhat did I write?", self.cid, lambda *_: False
        )
        self.agent.ask("continue", self.cid, lambda *_: False)
        last = json.dumps(self.provider.received[-1])
        self.assertIn("Foxtail client", last)
        self.assertNotIn("Foxtail robot", last)

    def test_selective_reasoning(self):
        from jarvis.agent import reasoning_case

        for prompt in (
            "What is the minimum cost subject to these constraints?",
            "Start with x=7. Repeat x=(3*x+1)%17 three times.",
            "Find the root cause of this bug.",
        ):
            self.assertTrue(reasoning_case(prompt))
        for prompt in (
            "What is 2 + 2?",
            "Search my Instagram messages about a deadlock",
            "Answer directly. Solve the equation x+2=7.",
            "Where is my Inbox?",
        ):
            self.assertFalse(reasoning_case(prompt))

    def test_pin_avoids_reranking_and_rechecks_withdrawal_and_content(self):
        hits = self.search()
        chosen = hits[0]
        label = chosen["source_id"]
        with patch("jarvis.knowledge._ranked", side_effect=AssertionError):
            self.assertEqual(self.search(label=label)[0]["text"], chosen["text"])
            with self.db.connect() as c:
                c.execute(
                    "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',1) WHERE id=?",
                    (chosen["record_id"],),
                )
                c.execute("UPDATE chunks SET text='Updated' WHERE id=?", (hits[1]["id"],))
            self.assertEqual(self.search(label=label), [])
            self.assertEqual(self.search(label=hits[1]["source_id"]), [])

    def test_calculation_route_excludes_personal_and_tool_tasks(self):
        from jarvis.agent import standalone_calculation

        example = "Let x=2. Repeat x=x*3 five times."
        self.assertTrue(standalone_calculation(example))
        for more in (
            " Read my file.",
            " Use current_time.",
            " Write a script.",
            " Refer to the previous calculation.",
        ):
            self.assertFalse(standalone_calculation(example + more))

    def test_repeated_neighborhoods_leave_each_citation_once(self):
        from jarvis import qwen4

        items = self.search()
        nearby = dict(
            id="other",
            title="New",
            content="other nearby note",
            author="tester",
            role="user",
            thread_id="synthetic",
            platform="chatgpt",
            occurred_at="2026-01-01",
        )
        for item in items:
            item["context"] = [nearby, {**nearby, "id": items[0]["record_id"]}]
        with patch.object(self.retriever, "search", return_value=items):
            prompt, refs = self.agent._context("Foxtail", qwen4.ABLITERATED_MODEL)
        ids = [ref.get("record_id") for ref in refs]
        self.assertCountEqual(ids, [items[0]["record_id"], items[1]["record_id"], "other"])
        self.assertEqual(prompt.count("other nearby note"), 1)
        self.assertEqual(len(items[0]["context"]), 2)
