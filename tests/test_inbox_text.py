"""Check bare-header filtering on real importer chunk boundaries, using only RAM."""

import sqlite3
import unittest

from jarvis.inbox_text import HAS_CONTENT_SQL, message_body
from jarvis.ingestion import iter_chunks


class InboxTextTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.record = dict(
            title="Harbor's notes",
            platform="instagram",
            kind="message",
            author="Pine 🦉",
            role="participant",
            occurred_at="2026-03-29T23:05:20+02:00",
        )

    def has_content(self, item):
        value = self.db.execute(
            f"""
            WITH c(ordinal,start_line,end_line,text) AS
                (VALUES (:ordinal,:start_line,:end_line,:text)),
                 r(kind,title,platform,author,role,occurred_at) AS
                (VALUES (:kind,:title,:platform,:author,:role,:occurred_at))
            SELECT {HAS_CONTENT_SQL} FROM c CROSS JOIN r
            """,
            item,
        ).fetchone()[0]
        self.assertIn(value, (0, 1))
        return bool(value)

    def header(self):
        r = self.record
        return (
            f"Title: {r['title']}\nPlatform: {r['platform']}\nKind: message\n"
            f"Author: {r['author']}\nRole: {r['role']}\nTime: {r['occurred_at'] or 'unknown'}\n\n"
        )

    def chunks(self, body):
        return [self.record | chunk for chunk in iter_chunks(self.header() + body)]

    def test_long_first_line_produces_two_exact_non_content_chunks(self):
        for stamp in (self.record["occurred_at"], None, ""):
            with self.subTest(stamp=stamp):
                self.record["occurred_at"] = stamp
                body = "x" * 1450
                chunks = self.chunks(body)
                self.assertEqual([self.has_content(c) for c in chunks], [False, False, True, True])
                self.assertEqual([message_body(c) for c in chunks], ["", "", "x" * 1400, "x" * 50])
                self.assertEqual("".join(message_body(c) for c in chunks), body)

    def test_partial_overlap_keeps_every_body_character(self):
        body = "g" * 1340
        bare, overlap = self.chunks(body)
        self.assertFalse(self.has_content(bare))
        self.assertEqual(
            (overlap["ordinal"], overlap["start_line"], overlap["end_line"]), (1, 6, 8)
        )
        self.assertTrue(overlap["text"].startswith("Time: "))
        self.assertTrue(self.has_content(overlap))
        self.assertEqual(message_body(overlap), body)

    def test_normal_messages_can_quote_exact_generated_lines(self):
        for body in (
            "ordinary text",
            "Title: a different title\n\nKeep the whole message.",
            self.header() + "quoted example",
            self.header().rstrip(),
            "Time: " + self.record["occurred_at"],
            "Someone wrote:\n" + self.header() + "Body",
        ):
            with self.subTest(body=body):
                [item] = self.chunks(body)
                original = dict(item)
                self.assertTrue(self.has_content(item))
                self.assertEqual(message_body(item), body)
                self.assertEqual(item, original)

    def test_keep_mismatched_legacy_and_non_message_fragments(self):
        header, overlap, *_ = self.chunks("y" * 1450)
        for item in (
            dict(header, kind="document"),
            dict(header, kind=None),
            dict(header, author="Someone else"),
            dict(header, title=None),
            dict(header, start_line=8, end_line=14),
            dict(header, ordinal=2),
            dict(header, text=header["text"] + "!"),
            dict(overlap, start_line=8, end_line=8),
            dict(overlap, ordinal=3),
            dict(overlap, occurred_at=None),
            dict(overlap, text="Time: Unknown"),
            dict(overlap, kind="attachment"),
        ):
            with self.subTest(ordinal=item["ordinal"], kind=item["kind"]):
                self.assertTrue(self.has_content(item))
                self.assertEqual(message_body(item), item["text"])

    def test_all_one_line_lengths_around_the_boundary_keep_the_body(self):
        for n in range(1240, 1411):
            with self.subTest(size=n):
                body = "p" * n
                chunks = self.chunks(body)
                kept = [c for c in chunks if self.has_content(c)]
                self.assertEqual("".join(map(message_body, kept)), body)
                self.assertTrue(all(message_body(c) for c in kept))
