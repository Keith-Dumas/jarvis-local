"""Disposable Inbox fixtures for ranking, snapshot freshness and precise excerpts."""

import json
import time
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import patch

from test_library_paging import LibraryFixture

from jarvis import inbox_lookup, knowledge
from jarvis.read_snapshot import snapshot
from jarvis.search_query import SearchLimit
from jarvis.tool_evidence import prepare_search_result
from jarvis.tools import ToolExecutor


class InboxDepthTests(LibraryFixture):
    def setUp(self):
        super().setUp()
        self.root = self.settings.inbox
        self.receipt = str(self.root / "synthetic" / "messages.zip")
        for i in range(1, 11):
            self.add(i)
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO import_inputs VALUES (?, 'stable', ?)", (self.receipt, self.batch)
            )
        self.store.identify("instagram", "Robin")

    def add(self, number, content="Cedar evidence", **kwargs):
        stamp = kwargs.pop("occurred_at", f"2026-11-01T00:{number // 60:02}:{number % 60:02}Z")
        record = self.record(
            number,
            author=kwargs.pop("author", "Robin"),
            kind="message",
            platform="instagram",
            content=content,
            occurred_at=stamp,
            **kwargs,
        )
        self.batch = self.origin(7, record, member=f"thread{number}/text.txt")
        return record

    def find(self, query="Cedar", **kwargs):
        return inbox_lookup.lookup(self.db, self.root, query, **kwargs)

    def test_exact_conversation_beats_a_shorter_title_before_rank_limit(self):
        # A busy conversation can mention the second one's name often enough
        # to fill both the ordinary shortlist and all ten Inbox pages.
        target = self.add(11, "Depot West " + "notes " * 100, thread_id="west")
        for number in range(12, 96):
            self.add(number, "Depot West", thread_id="central")
        with self.db.connect() as c:
            c.execute("UPDATE import_records SET title='Depot' WHERE thread_id='central'")
            c.execute("UPDATE import_records SET title='Depot West' WHERE thread_id='west'")
        for query in ("Depot West", "depot WEST"):
            with self.subTest(query=query):
                inbox = self.find(query)
                library = self.retriever.search(query, semantic=False)
                self.assertEqual([row["record_id"] for row in inbox], [target])
                self.assertEqual([row["record_id"] for row in library], [target])
                self.assertEqual(
                    self.find(query, label=inbox[0]["source_id"])[0]["record_id"], target
                )

    def test_equal_relevance_uses_event_clock_then_stable_ids_across_pages(self):
        self.add(11, occurred_at="2026-11-01T03:00:02+04:00")
        first = self.find()
        self.assertEqual([int(item["record_id"], 16) for item in first], list(range(10, 2, -1)))
        self.assertTrue(all(row["has_more"] and row["search_limited"] for row in first))
        with patch("jarvis.knowledge._ranked", side_effect=AssertionError):
            rest = self.find(page=1)
            self.assertEqual([int(item["record_id"], 16) for item in rest], [2, 1, 11])
            self.assertFalse(any(row.get("has_more") for row in rest))
            self.assertEqual(self.find(page=2), [])
            first[0]["text"] = "Corrupted by caller"
            self.assertEqual(self.find()[0]["text"], "Cedar evidence")
        selected = rest[-1]["source_id"]
        # Force a fresh snapshot too, as after a process restart.
        with self.db.connect() as c:
            c.execute("UPDATE imports SET updated_at='later'")
        with patch.object(inbox_lookup, "_HINTS", OrderedDict()):
            pinned = self.find(label=selected)
            self.assertEqual([item["source_id"] for item in pinned], [selected])

    def test_model_can_page_without_escaping_scope_or_ranking_by_import_label(self):
        self.add(11, "Kind: message\nPlatform: Instagram\nCedar evidence", author="Peer")
        self.assertFalse(self.find("nonexistentxyz message"))
        self.assertFalse(self.find("nonexistentxyz instagram"))
        self.assertTrue(self.find("Instagram"))
        tools = ToolExecutor(
            self.workspace, self.db, self.retriever, inbox=SimpleNamespace(root=self.root)
        )

        def invoke(page):
            return json.loads(
                tools.execute(
                    "inbox_search",
                    {"query": "Cedar", "page": page, "owner_only": False},
                    lambda *_: False,
                    knowledge_filters={"owner_only": True, "platform": "instagram"},
                )
            )

        first, second = invoke(0)["result"], invoke(1)["result"]
        self.assertTrue(first[0]["has_more"])
        self.assertEqual(len(second), 2)
        self.assertTrue(all(item["author_is_self"] for item in first + second))
        self.assertFalse(invoke(10)["ok"])
        self.assertFalse(invoke(True)["ok"])

    def test_up_to_eighty_and_no_page_coercion(self):
        for number in range(11, 83):
            self.add(number)
        pages = [self.find(page=i) for i in range(10)]
        self.assertEqual(len({row["source_id"] for group in pages for row in group}), 80)
        self.assertTrue(all(page[0]["has_more"] for page in pages[:-1]))
        self.assertFalse(pages[-1][0].get("has_more"))
        self.assertTrue(pages[-1][0]["search_limited"])
        for invalid in (True, -1, 10, "0", 0.0, None):
            with self.assertRaises(ValueError):
                self.find(page=invalid)

    def test_scope_rechecked_for_insert_withdrawal_exclusion_and_receipt_loss(self):
        self.assertEqual(self.find("Teal"), [])
        self.add(11, "Teal cedar", author="Peer")
        self.assertTrue(self.find("Teal"))
        self.assertFalse(self.find("Teal", owner_only=True))
        self.assertFalse(self.find("Teal", platform="github"))
        selected = self.find("Teal")[0]["source_id"]
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO app_settings VALUES ('private_archive_prefixes',?)",
                (json.dumps(["thread11/"]),),
            )
        self.assertFalse(self.find("Teal"))
        self.assertFalse(self.find("Teal", label=selected))
        self.assertFalse(self.retriever.search("Teal", semantic=False))
        around = knowledge.neighbors(self.db, f"{10:064x}")
        self.assertNotIn("Peer", [item["author"] for item in around])
        with self.db.connect() as c:
            c.execute(
                "UPDATE app_settings SET value=? WHERE name='private_archive_prefixes'",
                (json.dumps(["synthetic/"]),),
            )
        self.assertFalse(self.find())
        self.assertFalse(self.find("Teal", label=selected))
        with self.db.connect() as c:
            c.execute("DELETE FROM app_settings WHERE name='private_archive_prefixes'")
        self.assertTrue(self.find("Teal"))
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET metadata=? WHERE author='Peer'",
                (json.dumps({"withdrawn": True}),),
            )
        self.assertFalse(self.find("Teal"))
        with self.db.connect() as c:
            c.execute("DELETE FROM import_inputs")
        self.assertFalse(self.find())

    def test_partial_fallback_and_limited_slow_reads_are_distinguished(self):
        hit = self.find("Cedar unrealword")[0]
        self.assertTrue(hit["partial_match"])
        self.assertTrue(self.find("Cedar unrealword", label=hit["source_id"])[0]["partial_match"])
        self.assertNotIn("partial_match", self.find("Cedar evidence")[0])
        for i in range(11, 45):
            self.add(i)
        # Only the batch cutoff fires. The hard SQL deadline remains in the future.
        start = time.monotonic()
        ticks = iter([start])
        with patch("jarvis.knowledge.monotonic", side_effect=lambda: next(ticks, start + 1)):
            limited = self.find()[0]
        self.assertTrue(limited["time_limited"])
        # Following a result by label can skip the expensive ranking pass.
        # It must carry the same sampling warnings as the original search.
        with patch("jarvis.knowledge._ranked", side_effect=AssertionError):
            [selected] = self.find(label=limited["source_id"])
        for field in ("time_limited", "ranking_limited", "search_limited"):
            self.assertTrue(selected.get(field), field)
        self.assertTrue(inbox_lookup.preview([selected])[0]["ranking_limited"])
        self.assertNotIn("time_limited", self.find()[0])

    def test_cache_is_bounded_and_never_stores_user_text_or_search_phrases(self):
        self.find()
        for number in range(40):
            self.find("obscurequery" + str(number))
        with snapshot(self.db, "inbox_lookup") as (c, cache):
            self.assertEqual(len(cache["pages"]), 32)
            for text in ("obscurequery", "Cedar", "Robin"):
                self.assertNotIn(text, repr(cache))
            self.assertEqual(c.execute("PRAGMA query_only").fetchone()[0], 1)
            with self.assertRaises(SearchLimit):
                with snapshot(self.db, "inbox_lookup", timeout=0.01):
                    self.fail("Unexpected second reader")

    def test_excerpt_preserves_real_match_citation_line_and_original_characters(self):
        text = "planet is a different word\n" + "padding\n" * 148 + "The plan is café"
        self.add(11, text)
        with self.db.connect() as c:
            c.execute("UPDATE chunks SET end_line=150 WHERE text=?", (text,))
        for query in ("plan", "cafe"):
            [item] = self.find(query)
            [view] = inbox_lookup.preview([item])
            self.assertTrue(view["preview_offset"] > 0)
            self.assertIn("The plan is café", view["text"])
            self.assertNotIn("path", view)
            [(block, [source])] = inbox_lookup.evidence([item], 440)
            self.assertIn("The plan is café", block)
            self.assertLessEqual(len(block), 440)
            self.assertEqual(source["source_id"], item["source_id"])
            self.assertTrue(source["start_line"] > 1)
            self.assertEqual(source["end_line"], 150)
            self.assertTrue(text.endswith(source["text"]))
            raw = json.dumps({"ok": True, "result": [item]})
            body, [tool] = prepare_search_result(raw, None, max_chars=1120)
            self.assertLessEqual(len(body), 1120)
            self.assertIn("The plan is café", tool["text"])
            self.assertEqual(tool["end_line"], 150)
            self.assertEqual(item["text"], text)
