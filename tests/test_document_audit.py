"""Synthetic document checks, without the app, models, files or network."""

import hashlib
import json
import os
import resource
import subprocess
import sys
import unittest
import zlib
from codecs import BOM_UTF8
from pathlib import Path
from unittest.mock import patch

from jarvis import document_audit as audit


class DocumentAudit(unittest.TestCase):
    def inspect(self, data, kind="text"):
        digest = hashlib.sha256(data).hexdigest()
        self.assertIsNone(audit.validate_text(data, kind))
        result = audit.inspect_text(data, kind)
        self.assertEqual(result["kind"], kind)
        self.assertEqual(result["bytes"], len(data))
        self.assertEqual(result["sha256"], digest)
        self.assertEqual(result["compressed_bytes"], len(zlib.compress(data, 6)))
        verified = audit.validate_report(result, kind, len(data), digest)
        self.assertEqual(result, verified)
        self.assertIsNot(result, verified)
        return result

    def test_empty_bom_and_final_newlines(self):
        for data, lines, blanks in (
            (b"", 0, 0),
            (BOM_UTF8, 0, 0),
            (b"\r\n", 1, 1),
            (b"\n\r", 2, 2),
            (b"\r\r\n", 2, 2),
            (b"\t\r\n \r\nx\n", 3, 2),
            (b"a\nb", 2, 0),
        ):
            with self.subTest(data=data):
                row = self.inspect(data)
                self.assertEqual((row["lines"], row["blank_lines"]), (lines, blanks))
                self.assertEqual(row["duplicate_lines"], 0)
                self.assertEqual(row["words"], lines - blanks)
                self.assertEqual(row["invalid_json"], 0)
                self.assertEqual(row["examples"], 0)

    def test_duplicate_semantics_unicode_and_privacy(self):
        sample = "fixture-cabin\u2003é"
        source = (
            BOM_UTF8
            + (
                f"{sample}\r\n\n{sample}\t\n{sample}\r{sample}\r\n"
                "\u2002\n\n\t\nFixture-cabin\u2003é\n💡"
            ).encode()
        )
        result = self.inspect(source)
        self.assertEqual(result["lines"], 10)
        self.assertEqual(result["words"], 11)
        self.assertEqual(result["blank_lines"], 4)
        self.assertEqual(result["duplicate_lines"], 2)
        self.assertNotIn("cabin", json.dumps(result))
        self.assertNotIn(hashlib.sha256(sample.encode()).hexdigest(), json.dumps(result))

    def test_jsonl_examples_only_count_structural_matches(self):
        def chat(role, content):
            return {"role": role, "content": content}

        user, answer = chat("user", "fixture"), chat("assistant", "answer")
        pair = {"prompt": "fixture", "response": "private-result"}
        records = [
            pair,
            pair,
            {"messages": [chat("system", "fake"), user, answer, user, answer]},
            {"messages": [user, answer], **pair},
            {"messages": [answer, user]},
            {"messages": [user, chat("assistant", "   ")]},
            {"messages": [user, 123, answer]},
            {"messages": [user, chat("assistant", ["text"])]},
            {"messages": {"user": "fixture", "assistant": "fake"}},
            {"prompt": False, "response": "yes"},
            {"prompt": "q", "response": "\x00"},
            {"prompt": "q", "response": None},
            {"prompt": "q", "response": "  "},
            {"prompt": 123, "response": 123.4},
            42,
            [pair],
            None,
            True,
        ]
        data = BOM_UTF8 + ("\n".join(json.dumps(row) for row in records) + "\n\t\n").encode()
        result = self.inspect(data, "jsonl")
        self.assertEqual(result["examples"], 4)
        self.assertEqual(result["invalid_json"], 0)
        self.assertEqual(result["blank_lines"], 1)
        self.assertEqual(result["duplicate_lines"], 1)
        self.assertNotIn("fixture", json.dumps(result))
        self.assertNotIn("private-result", json.dumps(result))
        self.assertEqual(self.inspect(data)["examples"], 0)

    def test_jsonl_pathological_records_are_counted_without_execution(self):
        malformed = [
            b'{"prompt":"X","response":"Y","response":null}',
            b"NaN",
            b"Infinity",
            b"-Infinity",
            b'{"a":[1,2,]}',
            b'{"bad":"\\ud800"}',
            b'{"\\udc00":1}',
            b"[" * 65 + b"]" * 65,
            b"[" * 3600,
            b"__import__('math').sqrt(4)",
            b'{"x":1}{"y":2}',
        ]
        valid = [
            b"1e99999",
            b"1" * 60_000,
            b"[" * 64 + b"]" * 64,
            b'"\\ud83d\\ude07"',
            b'{"prompt":"a","response":"b"}',
        ]
        result = self.inspect(b"\r\n".join(malformed + valid), "jsonl")
        self.assertEqual(result["invalid_json"], len(malformed))
        self.assertEqual(result["examples"], 1)
        self.assertEqual(result["lines"], len(malformed) + len(valid))

    def test_repeated_records_keep_per_line_counts_and_forget_them_afterwards(self):
        pair = b'{"prompt":"one two","response":"three"}'
        bad = b'{"key":1,"key":2}'
        data = b"\n".join([pair, bad, b"null", bad, pair, b"null"])
        with patch.object(audit, "_example", wraps=audit._example) as parse:
            first = self.inspect(data, "jsonl")
            self.assertEqual(parse.call_count, 3)
            self.assertEqual(self.inspect(data, "jsonl"), first)
            self.assertEqual(parse.call_count, 6)
        self.assertEqual(first["duplicate_lines"], 3)
        self.assertEqual(first["invalid_json"], 2)
        self.assertEqual(first["examples"], 2)
        self.assertEqual(first["words"], 8)

    def test_large_reports_match_under_a_thread_limit(self):
        data = ("a\u2002b\tc " * 512 + "\n").encode() * 265
        self.assertGreater(len(data), 1024**2)
        expected = self.inspect(data)
        self.assertEqual(expected["words"], 3 * 512 * 265)
        with patch(
            "concurrent.futures.ThreadPoolExecutor.submit", side_effect=RuntimeError
        ) as submit:
            self.assertEqual(self.inspect(data), expected)
            submit.assert_called_once()
        with self.assertRaises(ValueError):
            audit.inspect_text(data + b"\x00", "text")

    def test_lf_fast_path_accepts_only_exact_byte_limit(self):
        data = b"a" * audit.MAX_LINE_BYTES
        for ending in (b"", b"\n", b"\nmore", b"\r\n"):
            self.assertEqual(self.inspect(data + ending)["words"], 1 + (ending == b"\nmore"))
            with self.assertRaises(ValueError):
                audit.inspect_text(data + b"x" + ending, "text")

    def test_buffer_and_kind_gate(self):
        kind = "text"
        for data in (False, "", None, 1, memoryview(b"x"), bytearray(b"hello")):
            with self.subTest(type=type(data)), self.assertRaises(ValueError):
                audit.validate_text(data, kind)
        for kind in (True, None, "TEXT", "json", "text\n", [], {}):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                audit.inspect_text(b"", kind)

    def test_binary_or_invalid_text_never_returns_content(self):
        for bad in (b"\x00", b"\xff", b"\x1b", b"\x7f", b"\xc2\x81", b"\xed\xa0\x80", b"\xf0"):
            for fn in (audit.inspect_text, audit.validate_text):
                with self.subTest(bad=bad, fn=fn.__name__), self.assertRaises(ValueError) as caught:
                    fn(b"synthetic-secret\n" + bad, "text")
                self.assertNotIn("synthetic-secret", str(caught.exception))

    def test_line_bounds_are_in_bytes_and_allow_crlf(self):
        row = "💡".encode() * (audit.MAX_LINE_BYTES // 4)
        result = self.inspect(BOM_UTF8 + row + b"\r\n" + row)
        self.assertEqual(result["duplicate_lines"], 1)
        self.assertEqual(self.inspect(b"x\n" * audit.MAX_LINES)["lines"], audit.MAX_LINES)
        for data in (
            b"x\n" * audit.MAX_LINES + b"X",
            b"\n" * (audit.MAX_LINES + 1),
            row + b"x",
            row + b"x\r\n",
            b"x" * (audit.MAX_BYTES + 1),
        ):
            with self.subTest(length=len(data)), self.assertRaises(ValueError):
                audit.validate_text(data, "text")

    def test_report_binding_and_schema(self):
        row = self.inspect(b"n\nx\nX\n", "jsonl")
        args = ("jsonl", row["bytes"], row["sha256"])
        for key in row:
            dropped = row.copy()
            del dropped[key]
            with self.subTest(drop=key), self.assertRaises(ValueError):
                audit.validate_report(dropped, *args)
            for bad in (False, None, 1.0, -1, {}, [], "fixture-hidden"):
                with self.subTest(key=key, value=bad), self.assertRaises(ValueError) as caught:
                    audit.validate_report(dict(row, **{key: bad}), *args)
                self.assertNotIn("fixture-hidden", str(caught.exception))
        for value in (None, [], "x", {**row, "extra": "hidden"}, {**row, 1: 1}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                audit.validate_report(value, *args)
        for kind, size, digest in (
            ("text", row["bytes"], row["sha256"]),
            ("jsonl", row["bytes"] + 1, row["sha256"]),
            ("jsonl", True, row["sha256"]),
            ("jsonl", row["bytes"], "e" * 64),
            ("jsonl", row["bytes"], row["sha256"].upper()),
        ):
            with self.subTest(kind=kind, size=size), self.assertRaises(ValueError):
                audit.validate_report(row, kind, size, digest)

    def test_report_relationships_and_ranges(self):
        row = self.inspect(b"ab\n\nab\n")
        args = ("text", row["bytes"], row["sha256"])
        for key, bad in (
            ("lines", 0),
            ("lines", 8),
            ("words", 4),
            ("words", 0),
            ("blank_lines", 4),
            ("duplicate_lines", 2),
            ("examples", 1),
            ("invalid_json", 1),
            ("compressed_bytes", 8),
            ("compressed_bytes", 10**12),
        ):
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                audit.validate_report(dict(row, **{key: bad}), *args)
        row["kind"] = "jsonl"
        with self.assertRaises(ValueError):
            audit.validate_report(dict(row, examples=2, invalid_json=1), "jsonl", *args[1:])

    def test_immutable_limits_cannot_raise_a_stricter_cap(self):
        limits = {
            resource.RLIMIT_AS: (resource.RLIM_INFINITY, resource.RLIM_INFINITY),
            resource.RLIMIT_CPU: (8, 10),
            resource.RLIMIT_CORE: (0, resource.RLIM_INFINITY),
        }
        with (
            patch.object(resource, "getrlimit", side_effect=limits.get),
            patch.object(resource, "setrlimit", side_effect=limits.__setitem__),
        ):
            audit._limits()
        self.assertEqual(limits[resource.RLIMIT_CORE], (0, 0))
        self.assertEqual(limits[resource.RLIMIT_CPU], (8, 8))
        self.assertEqual(limits[resource.RLIMIT_AS], (384 * 1024**2,) * 2)

    def cli(self, data, *args):
        return subprocess.run(
            [sys.executable, "-I", str(Path(audit.__file__)), *args],
            input=data,
            capture_output=True,
            timeout=10,
            check=False,
            env={"HOME": os.environ["HOME"]},
        )

    def test_cli_single_line_exact_cap_no_traceback(self):
        block = b"x" * (audit.MAX_LINE_BYTES - 1) + b"\n"
        data = block * (audit.MAX_BYTES // len(block))
        result = self.cli(data, "text")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, b"")
        self.assertLess(len(result.stdout), 512)
        self.assertEqual(result.stdout.count(b"\n"), 1)
        self.assertEqual(json.loads(result.stdout), self.inspect(data))
        self.assertEqual(json.loads(self.cli(b"{}", "jsonl").stdout)["invalid_json"], 0)
        for body, args in (
            (data + b"a", ("text",)),
            (b"hidden\xff", ("jsonl",)),
            (b"", ()),
            (b"", ("text", "extra")),
            (b"", ("other",)),
        ):
            with self.subTest(length=len(body), args=args):
                failure = self.cli(body, *args)
                self.assertNotEqual(failure.returncode, 0)
                self.assertEqual((failure.stdout, failure.stderr), (b"", b""))


if __name__ == "__main__":
    unittest.main()
