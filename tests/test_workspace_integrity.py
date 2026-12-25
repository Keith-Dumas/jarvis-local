"""Synthetic workspace files only. No shell commands or external dependencies."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from jarvis import workspace_integrity as integrity
from jarvis.workspace import Workspace


class WorkspaceIntegrityTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = root / "test-workspace"
        self.root.mkdir()
        self.files = Workspace(self.root)
        self.first = self.root / "first"
        self.second = self.root / "second"
        self.data = b"fictional-private-value\x00\xff"
        self.first.write_bytes(self.data)
        self.second.write_bytes(self.data)

    def checksum(self, path="first", *, cancel=None, **kwargs):
        return integrity.dispatch(
            self.files, "workspace_checksum", dict(path=path, **kwargs), cancel
        )

    def compare(self, left="first", right="second", cancel=None):
        return integrity.dispatch(
            self.files, "workspace_compare", dict(left=left, right=right), cancel
        )

    def test_binary_and_empty_file_digest_and_case_insensitive_expectation(self):
        for data in (self.data, b""):
            self.first.write_bytes(data)
            expected = hashlib.sha256(data).hexdigest()
            raw = self.checksum()
            self.assertEqual(raw, {"bytes": len(data), "sha256": expected})
            self.assertEqual(
                self.checksum(expected_sha256=expected.upper()), dict(raw, matches=True)
            )
            self.assertEqual(self.checksum(expected_sha256="0" * 64), dict(raw, matches=False))
            self.assertEqual(self.first.read_bytes(), data)

    def test_comparisons_return_only_length_and_digest(self):
        result = self.compare()
        self.assertTrue(result["identical"])
        self.assertEqual(result["left"], self.checksum())
        self.assertEqual(result["right"], result["left"])
        for private in ("first", "second", "fictional-private-value", str(self.root)):
            self.assertNotIn(private, json.dumps(result))
        self.assertTrue(self.compare(left="second")["identical"])
        self.second.write_bytes(b"x" * len(self.data))
        self.assertFalse(self.compare()["identical"])
        self.second.write_bytes(self.data + b"x")
        self.assertFalse(self.compare()["identical"])

    def test_malformed_arguments_do_not_open_workspace_files(self):
        with patch.object(self.files, "opened") as opened:
            for digest in [
                None,
                123,
                True,
                "a" * 63,
                "b" * 65,
                "g" * 64,
                "1" * 64 + "\n",
                "０" * 64,
            ]:
                with self.assertRaises(ValueError):
                    self.checksum(expected_sha256=digest)
            for path in ("", None, False, "x" * 4001, str(self.first)):
                with self.assertRaises(ValueError):
                    self.compare(right=path)
            for name, args in (
                ("workspace_checksum", {"path": "first", "execute": True}),
                ("workspace_compare", {"left": "second"}),
                ("workspace_compare", []),
                ("workspace_other", {"path": "first"}),
            ):
                with self.assertRaises(ValueError):
                    integrity.dispatch(self.files, name, args)
            opened.assert_not_called()

    def test_special_files_escapes_links_and_directories_rejected_before_read(self):
        outside = self.root.parent / "outside"
        outside.write_text("synthetic data")
        (self.root / "symlink").symlink_to(outside)
        (self.root / "ancestor").symlink_to(self.root.parent)
        (self.root / "hardlink").hardlink_to(outside)
        os.mkfifo(self.root / "fifo")
        with patch.object(os, "read") as read:
            for item in (
                "../outside",
                "symlink",
                "ancestor/outside",
                "hardlink",
                "fifo",
                ".",
                "missing",
                "a\0b",
            ):
                with self.subTest(item=item), self.assertRaises((ValueError, PermissionError)):
                    self.compare(right=item)
            read.assert_not_called()

    def test_large_sparse_file_rejected_before_either_file_is_read(self):
        with self.second.open("wb") as out:
            out.truncate(256 * 1024**2 + 1)
        with patch.object(os, "read") as read, self.assertRaisesRegex(ValueError, "256 MiB"):
            self.compare()
        read.assert_not_called()

    def test_bounded_chunks_handle_short_reads_and_unicode_subpaths(self):
        folder = self.root / "nested"
        folder.mkdir()
        file = folder / "résumé"
        data = b"0123456789" * 128000
        file.write_bytes(data)
        original = os.read

        def short(fd, count):
            self.assertLessEqual(count, 256 * 1024)
            return original(fd, min(count, 16000))

        with patch.object(os, "read", side_effect=short) as read:
            result = self.checksum("nested/résumé")
        self.assertGreater(read.call_count, 1)
        self.assertEqual(result, dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest()))

    def test_cancellation_before_open_and_mid_read_closes_handles(self):
        event = Event()
        event.set()
        with (
            patch.object(self.files, "opened") as opened,
            self.assertRaisesRegex(ValueError, "cancelled"),
        ):
            self.compare(cancel=event)
        opened.assert_not_called()
        event.clear()
        handles = []
        original = os.read

        def stop(fd, count):
            handles.append(fd)
            event.set()
            return original(fd, min(count, 4))

        with (
            patch.object(os, "read", side_effect=stop),
            self.assertRaisesRegex(ValueError, "cancelled"),
        ):
            self.checksum(cancel=event)
        self.assertEqual(len(handles), 1)
        with self.assertRaises(OSError):
            os.fstat(handles[0])

    def test_comparison_shares_a_deadline(self):
        original = integrity._hash
        with patch.object(integrity, "monotonic", return_value=100) as now:

            def slow(*args):
                result = original(*args)
                now.return_value = 104
                return result

            with (
                patch.object(integrity, "_hash", side_effect=slow),
                self.assertRaisesRegex(ValueError, "timed out"),
            ):
                self.compare()

    def test_refuse_truncated_or_growing_files(self):
        for content in (b"", self.data + b"extra"):
            self.first.write_bytes(self.data)
            original = os.read

            def changed(fd, count):
                self.first.write_bytes(content)
                return original(fd, count)

            with (
                patch.object(os, "read", side_effect=changed),
                self.assertRaisesRegex(ValueError, "changed"),
            ):
                self.checksum()

    def test_same_size_overwrite_on_first_file_while_hashing_second_is_detected(self):
        original = integrity._hash

        def changed(*args):
            result = original(*args)
            if result["bytes"] == 1:
                self.first.write_bytes(b"a" * len(self.data))
                os.utime(self.first, ns=(100, 100))
            return result

        self.second.write_bytes(b"x")
        with (
            patch.object(integrity, "_hash", side_effect=changed),
            self.assertRaisesRegex(ValueError, "changed"),
        ):
            self.compare()

    def test_reopen_after_hash_detects_parent_directory_replacement(self):
        folder = self.root / "folder"
        folder.mkdir()
        (folder / "item").write_bytes(self.data)
        original = integrity._hash

        def replace(*args):
            result = original(*args)
            folder.rename(self.root / "replaced")
            folder.mkdir()
            (folder / "item").write_bytes(self.data)
            return result

        with (
            patch.object(integrity, "_hash", side_effect=replace),
            self.assertRaisesRegex(ValueError, "changed"),
        ):
            self.checksum("folder/item")
