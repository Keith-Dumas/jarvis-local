from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.import_staging import batches, stage
from jarvis.importers.formats import parse_member
from jarvis.importers.streaming import _GuardedReader, iter_json_records


class BoundedRead(io.BytesIO):
    def __init__(self, raw, *, chunk_size=65536):
        super().__init__(raw)
        self.chunk_size = chunk_size
        self.biggest_read = 0

    def read(self, size=-1):
        if size < 0:
            raise AssertionError("Streaming importer attempted an unbounded read")
        self.biggest_read = max(self.biggest_read, size)
        return super().read(min(size, self.chunk_size))


def conversation(ident="conversation-one"):
    def message(ident, parent, role, parts):
        return {
            "parent": parent,
            "message": {
                "id": ident,
                "author": {"role": role},
                "create_time": 1700000000.25,
                "content": {"content_type": "text", "parts": parts},
            },
        }

    return {
        "id": ident,
        "title": "Fixture title",
        "mapping": {
            "user": message("user", None, "user", ["My name is Fixture."]),
            "assistant": message("assistant", "user", "assistant", ["An attributed reply"]),
            "inactive": message("inactive", "user", "assistant", ["Old reply"]),
        },
        "current_node": "assistant",
    }


class StreamingImportTests(unittest.TestCase):
    def stream(self, data, name="fixture.json"):
        raw = json.dumps(data, ensure_ascii=False).encode()
        source = BoundedRead(raw)
        result = list(iter_json_records(source, name))
        self.assertLessEqual(source.biggest_read, 65536)
        return result

    def test_existing_shapes_preserve_ids_and_locators(self):
        meta = {
            "participants": [{"name": "Fixture"}],
            "messages": [
                {"sender_name": "Fixture", "timestamp_ms": 1700000000000, "content": "Hi"},
                {"sender_name": "Other", "timestamp_ms": 1700000001000, "photos": [{"uri": "p"}]},
            ],
            # Metadata intentionally follows the potentially very large message array.
            "title": "Chat title",
            "thread_path": "messages/inbox/fixture",
        }
        fixtures = [
            (conversation(), "conversation.json"),
            ([conversation(), conversation("two")], "conversations.json"),
            ({"conversations": [conversation(), conversation("two")]}, "data.json"),
            (meta, "instagram/message_1.json"),
            (
                [{"type": "user", "url": "https://github.com/fixture", "login": "fixture"}],
                "users.json",
            ),
            ([{"value": 1}, {"value": 2.5}, [1, 2], "scalar"], "generic.json"),
            ({"items": [1, 2], "plain": "value"}, "object.json"),
        ]
        for data, name in fixtures:
            with self.subTest(name=name):
                raw = json.dumps(data, ensure_ascii=False).encode()
                expected = parse_member(name, raw, len(raw), "test-hash")
                records = self.stream(data, name)
                self.assertEqual([r.data() for r in records], [r.data() for r in expected])
                self.assertEqual([r.id for r in records], [r.id for r in expected])

    def test_spool_preserves_metadata_identity_and_bounds_large_batches(self):
        messages = [
            {"sender_name": "A", "content": "short"},
            {"sender_name": "B", "content": "first", "photos": [{"uri": "fixture"}]},
            {"sender_name": "A", "content": "text 🌟" * 900},
            {"sender_name": "A", "content": "last"},
        ]
        data = {"messages": messages, "title": "Fixture", "thread_path": "inbox/test"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "instagram.json"
            source.write_text(json.dumps(data))
            spool, report = stage(source, source.name, root, lambda _: None)
            self.assertEqual(report["records"], 4)
            with patch("jarvis.import_staging.MAX_BATCH_BYTES", 1024):
                groups = list(batches(spool))
            self.assertEqual([len(group) for group in groups], [2, 1, 1])
            self.assertEqual([len(group) for group in batches(spool, size=3)], [3, 1])
            actual = [entry for group in groups for entry in group]
            expected = self.stream(data, source.name)
            self.assertEqual(actual, [(r, source.name) for r in expected])
            self.assertEqual([r.id for r, _ in actual], [r.id for r in expected])

    def test_branches_and_authorship_remain_attributed(self):
        records = self.stream([conversation()])
        self.assertEqual([r.role for r in records], ["user", "assistant", "assistant"])
        self.assertEqual([r.metadata["active_branch"] for r in records], [True, True, False])
        self.assertEqual({r.thread_id for r in records}, {"conversation-one"})

    def test_more_than_fifty_thousand_meta_messages_are_streamed(self):
        with tempfile.TemporaryFile() as source:
            source.write(b'{"messages":[')
            for index in range(50_025):
                if index:
                    source.write(b",")
                source.write(
                    json.dumps(
                        {
                            "sender_name": "Fixture",
                            "timestamp_ms": index * 1000,
                            "content": "Message",
                        }
                    ).encode()
                )
            source.write(b'],"title":"Late title","thread_path":"fixed-thread"}')
            count = 0
            for record in iter_json_records(source, "instagram.zip/messages/message_1.json"):
                count += 1
                self.assertEqual(record.title, "Late title")
                self.assertEqual(record.thread_id, "fixed-thread")
            self.assertEqual(count, 50_025)
            self.assertEqual(record.locator, "messages[50024]")

    def test_large_generic_array_yields_before_reading_the_whole_file(self):
        raw = b"[" + b",".join(b'{"value":1}' for _ in range(20000)) + b"]"
        source = BoundedRead(raw)
        records = iter_json_records(source, "liked_posts.json")
        self.assertEqual(next(records).platform, "documents")
        self.assertLess(source.tell(), len(raw))
        self.assertEqual(1 + sum(1 for _ in records), 20000)

    def test_generic_large_root_object_splits_arrays_and_fields(self):
        data = {"header": "fixture", "events": [{"value": i} for i in range(30)]}
        with patch("jarvis.importers.streaming.MAX_VALUE_EVENTS", 20):
            records = self.stream(data)
        self.assertEqual(len(records), 31)
        self.assertEqual(records[0].locator, "$['header']")
        self.assertEqual(records[-1].locator, "$['events'][29]")
        self.assertIn('"value": 29', records[-1].content)

    def test_split_meta_threads_use_stable_member_path_when_metadata_missing(self):
        data = {"messages": [{"sender_name": "Fixture", "content": "Hello"}], "title": "Same"}
        one = self.stream(data, "instagram-part1.zip/messages/inbox/thread/message_1.json")[0]
        two = self.stream(data, "instagram-part2.zip/messages/inbox/thread/message_2.json")[0]
        other = self.stream(data, "instagram.zip/messages/inbox/other/message_1.json")[0]
        self.assertEqual(one.id, two.id)
        self.assertNotEqual(one.thread_id, other.thread_id)

    def test_truncation_and_trailing_junk_do_not_expose_private_fragments(self):
        for raw in [b'[{"private":"private-fragment"}', b'{} "private-fragment"', b"true false"]:
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(ValueError, "Invalid or truncated") as caught:
                    list(iter_json_records(io.BytesIO(raw), "fixture.json"))
                self.assertNotIn("private-fragment", str(caught.exception))

    def test_bom_escaping_and_chunk_boundaries(self):
        values = ['a"b', "\\", "\\\\", '\\"', "é", "escaped\\" * 20]
        raw = b"\xef\xbb\xbf" + json.dumps(values, ensure_ascii=False).encode()
        # BOM sniffing requires three bytes, while later parser reads may be very short.
        source = BoundedRead(raw, chunk_size=3)
        self.assertEqual(len(list(iter_json_records(source, "values.json"))), len(values))

    def test_escaped_quotes_use_block_guard_without_changing_input(self):
        values = ['a"b', "\\", "\\\\", '\\"', "é", "ends with a slash\\"]
        raw = json.dumps(values, ensure_ascii=False).encode()
        reader = _GuardedReader(BoundedRead(raw))
        with patch.object(reader, "_scan", side_effect=AssertionError("unexpected slow path")):
            self.assertEqual(reader.read(), raw)
            self.assertEqual(reader.read(), b"")
        self.assertEqual(len(list(iter_json_records(io.BytesIO(raw), "values.json"))), len(values))

    def test_escaped_quote_guard_matches_scanner_at_every_boundary(self):
        class Reference(_GuardedReader):
            def _simple_block(self, data):
                return False

        def observe(reader_type, raw, split):
            reader = reader_type(BoundedRead(raw))
            steps = []
            for size in (split, len(raw)):
                try:
                    block = reader.read(size)
                except ValueError as exc:
                    steps.append(str(exc))
                    break
                steps.append(
                    (
                        block,
                        reader.in_string,
                        # The scanner retains the previous count until the next opening quote.
                        reader.string_bytes if reader.in_string else 0,
                        reader.trailing_slashes,
                        reader.literal_tail,
                    )
                )
            return steps

        # Include odd and even runs of backslashes, UTF-8 and malformed escapes.
        values = ["é" + "\\" * n + '"' + "\\" * n for n in range(6)]
        encoded = json.dumps(values, ensure_ascii=False).encode()
        for raw, limit in (
            (encoded, 256),
            (encoded, 18),
            (b'["a\\"b",' + b"9" * 128 + b"]", 256),
            (b'["a\\"b",' + b"9" * 129 + b"]", 256),
            (b'["a\\"b",\\"malformed"]', 256),
        ):
            with patch("jarvis.importers.streaming.MAX_TOKEN_BYTES", limit):
                for split in range(1, len(raw)):
                    with self.subTest(split=split, length=len(raw), limit=limit):
                        self.assertEqual(
                            observe(_GuardedReader, raw, split), observe(Reference, raw, split)
                        )

    def test_string_and_numeric_limits_across_read_boundaries(self):
        encoded = json.dumps('start\\"middle🌟end', ensure_ascii=False).encode()
        for length in (1, 3, 7, 16, 128, 65536):
            for raw, limit, fails in [
                (b"[" + b"7" * 128 + b"]", 64, False),
                (b"[" + b"7" * 129 + b"]", 64, True),
                (b'["' + b"7" * 129 + b'"]', 129, False),
                (encoded, len(encoded) - 2, False),
                (encoded, len(encoded) - 3, True),
            ]:
                reader = _GuardedReader(BoundedRead(raw, chunk_size=length))
                with self.subTest(length=length, limit=limit, raw=raw):
                    with patch("jarvis.importers.streaming.MAX_TOKEN_BYTES", limit):
                        if fails:
                            with self.assertRaisesRegex(ValueError, "token limit|per-value"):
                                list(iter(reader.read, b""))
                        else:
                            self.assertEqual(b"".join(iter(reader.read, b"")), raw)

    def test_tokens_depth_and_records_are_bounded(self):
        with patch("jarvis.importers.streaming.MAX_TOKEN_BYTES", 32):
            with self.assertRaisesRegex(ValueError, "per-value"):
                list(iter_json_records(io.BytesIO(b'["' + b"x" * 50 + b'"]'), "huge.json"))
        with self.assertRaisesRegex(ValueError, "nesting"):
            list(iter_json_records(io.BytesIO(b"[" * 130 + b"0" + b"]" * 130), "deep.json"))
        with patch("jarvis.importers.streaming.MAX_VALUE_EVENTS", 20):
            with self.assertRaisesRegex(ValueError, "per-record"):
                self.stream([[1] * 30])


if __name__ == "__main__":
    unittest.main()
