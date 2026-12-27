"""Direct personal recall must hold the same sender and source scope on each path."""

import json
import unittest
from unittest.mock import patch

from test_library_paging import LibraryFixture

from jarvis import inbox_lookup
from jarvis.identity import exclude_account
from jarvis.retrieval import owner_question


class OwnerQuestionTests(unittest.TestCase):
    def test_direct_choices_confirmations_and_prior_wording(self):
        for query, expected in (
            ("What did I confirm about T15 on Instagram?", ("T15", "instagram")),
            (
                "What did I last decide in my Instagram messages regarding the route?",
                ("the route", "instagram"),
            ),
            ("What have I confirmed about T15?", ("T15", "")),
            ("WHAT did I choose for Project Atlas in ChatGPT?", ("Project Atlas", "chatgpt")),
            ("What was my last decision about shipping?", ("shipping", "")),
            ("What did I agree on in the meeting?", ("in the meeting", "")),
            ("What have I agreed on for the trip on Instagram?", ("for the trip", "instagram")),
            ("What did I confirm on Instagram for T15?", ("T15", "instagram")),
            ("What did I decide on Greenhouse on Instagram?", ("Greenhouse", "instagram")),
            ("What have I told ChatGPT about GitHub?", ("GitHub", "chatgpt")),
            ("What did I approve on GitHub about Package A?", ("Package A", "github")),
            ("What did I say about Instagram?", ("Instagram", "")),
            (
                "Which pickup gate did I most recently confirm on Instagram for the show?",
                ("the show", "instagram"),
            ),
            (
                "What exact branch name did I explicitly approve in ChatGPT for the renderer?",
                ("the renderer", "chatgpt"),
            ),
            ("What have I personally decided about T15?", ("T15", "")),
            ("What did I recently write about T15 on GitHub?", ("T15", "github")),
        ):
            with self.subTest(query=query):
                self.assertEqual(owner_question(query), expected)

    def test_no_guessed_sender_for_other_speakers_quotes_or_mixed_questions(self):
        for query in (
            "What did Taylor confirm about T15 on Instagram?",
            "What did we decide about T15?",
            "What did I ask Taylor to confirm about T15?",
            "What did ChatGPT tell me about T15?",
            "What did I and Taylor decide about T15?",
            "What did I confirm about T15 and what did Taylor confirm?",
            "What did I decide about T15? What did Taylor say?",
            "What did I decide in ChatGPT about T15 on Instagram?",
            "What did I choose on Instagram for T15 in ChatGPT?",
            "What did I confirm on Instagram?",
            "Which room did Taylor personally confirm on Instagram for T15?",
            "Which code did I confirm for T15 and what did Robin say?",
            "Which code did I confirm in ChatGPT for T15 on Instagram?",
            "Which note from Instagram did I approve in ChatGPT for T15?",
            "Which code did I confirm on Instagram?",
            'Summarize the question "What did I confirm about T15?"',
            "What did I confirm about T15\rWhat did Taylor confirm?",
        ):
            with self.subTest(query=query):
                self.assertIsNone(owner_question(query))


class ScopedRecallTests(LibraryFixture):
    def setUp(self):
        super().setUp()
        for number, platform, author, text in (
            (1, "instagram", "Seagrass", "T15 owner-note"),
            (2, "instagram", "Seafoam", "T15 peer-note"),
            (3, "chatgpt", "Local user", "T15 alternate-source"),
            (4, "chatgpt", "Assistant", "T15 assistant-note"),
            (5, "instagram", "Seafoam", "T99 peer-only"),
        ):
            key = self.record(
                number, kind="message", platform=platform, author=author, content=text
            )
            batch = self.origin(1, key)
            if number == 4:
                with self.db.connect() as c:
                    c.execute("UPDATE import_records SET role='assistant' WHERE id=?", (key,))
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO import_inputs VALUES (?,?,?)",
                (str(self.settings.inbox / "demo.zip"), "test", batch),
            )
        self.store.identify("instagram", "Seagrass")

    def test_same_restriction_for_library_and_direct_inbox_even_without_mine_toggle(self):
        for query, expected in (
            ("What did I confirm about T15 on Instagram?", "T15 owner-note"),
            ("What did I decide on T15 in ChatGPT?", "T15 alternate-source"),
            ("Which gate did I most recently confirm on Instagram for T15?", "T15 owner-note"),
            ("What branch did I explicitly approve for T15 in ChatGPT?", "T15 alternate-source"),
        ):
            with (
                self.subTest(query=query),
                patch(
                    "jarvis.retrieval.semantic_search",
                    side_effect=AssertionError("unexpected expansion"),
                ),
            ):
                [regular] = self.retriever.search(query)
                [direct] = inbox_lookup.lookup(self.db, self.settings.inbox, query)
                for item in (regular, direct):
                    self.assertTrue(item["author_is_self"])
                    self.assertEqual(item["text"], expected)
                    self.assertFalse(item.get("context"))
        question = "What have I confirmed about T15 on Instagram?"
        self.assertEqual(self.retriever.search(question, filters={"platform": "chatgpt"}), [])
        with self.assertRaises(ValueError):
            inbox_lookup.lookup(self.db, self.settings.inbox, question, platform="chatgpt")

    def test_no_widening_for_excluded_identity_or_peer_only_match(self):
        for query in (
            "What did I confirm about T99 on Instagram?",
            "What did I decide about T15 on GitHub?",
            "Which room did I personally confirm for T99 on Instagram?",
        ):
            self.assertEqual(self.retriever.search(query), [])
            self.assertEqual(inbox_lookup.lookup(self.db, self.settings.inbox, query), [])
        question = "What did I confirm about T15 on Instagram?"
        [hit] = inbox_lookup.lookup(self.db, self.settings.inbox, question)
        with self.db.connect() as c:
            exclude_account(c, "instagram", "Seagrass")
        self.assertEqual(self.retriever.search(question), [])
        self.assertEqual(
            inbox_lookup.lookup(self.db, self.settings.inbox, question, label=hit["source_id"]), []
        )

    def test_owner_search_omits_other_senders_and_their_roster_query(self):
        ordinary = self.retriever.search("T15", filters={"platform": "instagram"}, semantic=False)
        self.assertIn("Seafoam", json.dumps(ordinary[0]["conversation"]))
        with patch("jarvis.retrieval.conversation_attribution", side_effect=AssertionError):
            for matches in (
                self.retriever.search("Which gate did I confirm on Instagram for T15?"),
                self.retriever.search("T15", filters={"platform": "instagram"}, owner_only=True),
            ):
                [hit] = matches
                self.assertEqual(hit["author"], "Seagrass")
                self.assertTrue(hit["author_is_self"])
                self.assertNotIn("Seafoam", json.dumps(hit))
                self.assertNotIn("conversation", hit)

    def test_agent_enforces_scope_when_a_tool_requests_broader_results(self):
        def stream(model, messages, tools, cancel):
            self.assertIn("owner-attributed messages on instagram", messages[0]["content"])
            if messages[-1]["role"] == "user":
                call = {
                    "function": {
                        "name": "search_knowledge",
                        "arguments": {"query": "T15", "owner_only": False},
                    }
                }
                yield {"message": {"tool_calls": [call]}, "done": True}
            else:
                [match] = json.loads(messages[-1]["content"])["result"]
                self.assertEqual(match["text"], "T15 owner-note")
                for other in ("peer-note", "Seafoam", "alternate-source", "assistant-note"):
                    self.assertNotIn(other, json.dumps(messages))
                yield {"message": {"content": "Done"}, "done": True}

        with patch.object(self.provider, "chat_stream", side_effect=stream) as run:
            self.agent.ask(
                "What did I decide about T15 on Instagram?",
                self.agent.new_conversation(),
                lambda *_: False,
            )
            self.assertEqual(run.call_count, 2)
