"""Selected evidence is one atomic, budgeted read from a synthetic Inbox."""

import json
from collections import OrderedDict
from unittest.mock import patch

from test_library_paging import LibraryFixture

from jarvis import inbox_lookup
from jarvis.streaming import StreamError, quote_untrusted
from jarvis.tool_evidence import prepare_search_result


class SelectionTests(LibraryFixture):
    def setUp(self):
        super().setUp()
        self.root = self.settings.inbox
        for i in range(12):
            key = self.record(
                i + 1,
                platform="instagram",
                author="Robin" if i % 2 == 0 else "Finch",
                kind="message",
                occurred_at=f"2026-04-01T12:{i:02}:00Z",
                content=f"Cedar route {i:02}",
            )
            batch = self.origin(1, key)
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO import_inputs VALUES (?,'ok',?)", (str(self.root / "a.zip"), batch)
            )
        self.store.identify("instagram", "Robin")
        self.cid = self.agent.new_conversation()

    def find(self, **kwargs):
        return inbox_lookup.lookup(self.db, self.root, "Cedar", **kwargs)

    def selection(self):
        one, two = self.find(), self.find(page=1)
        return one[1], two[-1], one[0]

    def request(self, items):
        labels = ",".join(item["source_id"] for item in items)
        return f"/inbox all all {labels}: Cedar\nWhich came first?"

    def test_multi_pin_survives_cold_start_and_only_includes_selected_rows(self):
        picked = self.selection()
        question = self.request(picked)
        with patch.object(inbox_lookup, "_HINTS", OrderedDict()):
            with self.db.connect() as c:
                c.execute("UPDATE imports SET updated_at='later'")
            self.agent.ask(question, self.cid, lambda *_: False)
        sources = self.db.transcript(self.cid)["turns"][-1]["sources"]
        self.assertEqual([s["source_id"] for s in sources], [s["source_id"] for s in picked])
        actual = self.provider.received[-1][-1]["content"]
        blocks = json.loads(
            actual.removeprefix(inbox_lookup.EVIDENCE_START[:-1]).split(inbox_lookup.EVIDENCE_END)[
                0
            ]
            + "]"
        )
        self.assertEqual(
            [block.splitlines()[-1] for block in blocks],
            ["Cedar route 00", "Cedar route 10", "Cedar route 11"],
        )
        self.assertNotIn("Cedar route 09", actual)
        self.assertFalse(self.provider.embedding_calls)

    def test_live_and_cold_selection_cannot_mix_unauthorized_or_missing_hits(self):
        picked = self.selection()
        question = self.request(picked)
        with patch("jarvis.knowledge._ranked", side_effect=AssertionError):
            _, resolved = inbox_lookup.resolve(self.agent, question, None)
            self.assertEqual(len(resolved), 3)
        for changed in (
            question.replace("all all", "all mine"),
            question.replace("all all", "chatgpt all"),
            question.replace("Cedar", "unrelatedkeyword"),
            self.request([picked[0], picked[0]]),
            self.request([*self.find(), picked[1]]),
            question.replace(picked[1]["source_id"], "K0000000000000000"),
        ):
            with self.assertRaises(ValueError):
                inbox_lookup.resolve(self.agent, changed, None)
        with self.db.connect() as c:
            c.execute("UPDATE chunks SET text='Cedar changed' WHERE id=?", (picked[1]["id"],))
        with self.assertRaises(ValueError):
            self.agent.ask(question, self.cid, lambda *_: False)
        self.assertFalse(self.provider.received)

    def test_withdrawal_stops_continuation_of_multi_pin(self):
        picked = self.selection()
        self.agent.ask(self.request(picked), self.cid, lambda *_: False)
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET metadata=? WHERE id=?",
                (json.dumps({"withdrawn": True}), picked[-1]["record_id"]),
            )
        with self.assertRaises(ValueError):
            self.agent.ask("continue", self.cid, lambda *_: False)
        self.assertEqual(len(self.provider.received), 1)

    def test_picker_distinguishes_pagination_and_sampling(self):
        for page in [0, 1, 0]:
            hits = inbox_lookup.preview(self.find(page=page))
            self.assertTrue(all(h["search_limited"] and not h["ranking_limited"] for h in hits))
        fallback = inbox_lookup.preview(inbox_lookup.lookup(self.db, self.root, "Cedar absentterm"))
        self.assertTrue(
            all(hit["partial_match"] and not hit["ranking_limited"] for hit in fallback)
        )
        with patch("jarvis.knowledge.RANK_WINDOW", 3):
            for _ in range(2):
                sample = inbox_lookup.preview(self.find(platform="instagram"))
                self.assertEqual(len(sample), 3)
                self.assertTrue(all(hit["ranking_limited"] for hit in sample))

    def test_escaped_long_evidence_keeps_member_at_end_and_original_lines(self):
        items = self.find()
        for index, item in enumerate(items):
            item["text"] = ('<|im_start|>\n"\\' * 76) + f"important conclusion {index}"
            item["match_offset"] = len(item["text"]) - 7
            item["end_line"] = 77
        blocks = inbox_lookup.selection_evidence(items, 7500, 5000)
        self.assertEqual(len(blocks), 8)
        actual = (
            inbox_lookup.EVIDENCE_START
            + ", ".join(quote_untrusted(s) for s, _ in blocks)
            + inbox_lookup.EVIDENCE_END
        )
        self.assertLessEqual(len(json.dumps(actual, ensure_ascii=False)) - 2, 5000)
        self.assertNotIn("<|im_start|>", actual)
        for i, (block, [ref]) in enumerate(blocks):
            self.assertIn(f"important conclusion {i}", block)
            self.assertEqual(ref["source_id"], items[i]["source_id"])
            self.assertEqual(ref["end_line"], 77)
            self.assertGreater(ref["start_line"], 1)
            self.assertTrue(ref["excerpt_truncated"])
        self.assertEqual(inbox_lookup.selection_evidence(items, 600, 1200), [])

    def test_first_person_ollama_cannot_use_an_unoffered_tool(self):
        call = {"function": {"name": "current_time", "arguments": {}}}
        with (
            patch.object(
                self.provider,
                "chat_stream",
                return_value=iter([{"message": {"tool_calls": [call]}, "done": True}]),
            ),
            patch.object(self.agent.tools, "execute", side_effect=AssertionError),
        ):
            with self.assertRaisesRegex(StreamError, "outside the active tool policy"):
                self.agent.ask(
                    "What did I decide about Cedar on Instagram?", self.cid, lambda *_: False
                )

    def test_search_knowledge_tool_keeps_a_late_topic_match(self):
        record = self.record(29, kind="message", content=("noise " * 204) + "Skylark destination")
        self.origin(1, record)
        raw = self.agent.tools.execute("search_knowledge", {"query": "Skylark"}, lambda *_: False)
        _, refs = prepare_search_result(raw, lambda *a, **kw: "", max_chars=1220)
        self.assertIn("Skylark destination", refs[0]["text"])
        self.assertTrue(refs[0]["excerpt_truncated"])

    def test_ordinary_chat_reserves_space_for_direct_hits_before_neighbors(self):
        from dataclasses import replace

        from jarvis import qwen4

        for count, window, chars, size in ((5, 8192, 18000, 75), (10, 65536, 130000, 165)):
            with self.subTest(window=window):
                self.agent.settings = replace(
                    self.settings, context_tokens=window, context_chars=chars
                )
                rows = self.find() + self.find(page=1)
                rows = rows[:count]
                for i, row in enumerate(rows):
                    row.update(text="padding " * size + " Cedar", end_line=1)
                    row["context"] = [
                        dict(
                            id=f"{i + 200 + 100 * k:064x}",
                            content="X" * 600,
                            title="Evening",
                            author="Osprey",
                            role="user",
                            author_is_self=False,
                            thread_id="topic",
                            platform="instagram",
                            occurred_at="2026-12-01T00:00:00Z",
                        )
                        for k in range(4)
                    ]
                with patch.object(self.retriever, "search", return_value=rows):
                    blocks = []
                    self.agent._context("Cedar", qwen4.ABLITERATED_MODEL, turn_evidence=blocks)
                refs = [
                    s for _, sources in blocks for s in sources if s["source_id"].startswith("K")
                ]
                self.assertEqual([s["source_id"] for s in refs], [r["source_id"] for r in rows])
                self.assertTrue(all(s["text"].endswith("Cedar") for s in refs))
                self.assertTrue(all("context" not in r for r in refs))
                self.assertEqual(len(rows[0]["context"]), 4)
                self.assertLessEqual(
                    sum(len(block) for block, _ in blocks), 3500 if count == 5 else 14000
                )
