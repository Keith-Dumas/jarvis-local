"""Settings are private, validated and independent of any chats or loaded weights."""

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from jarvis.reasoning import get_effort, save_effort


class ReasoningTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.home / "reasoning-level"

    def test_profile_isolation_and_invalid_inputs(self):
        with patch.dict(os.environ, JARVIS_HOME=str(self.home)):
            self.assertEqual(get_effort(), "low")
            self.assertFalse(self.file.exists())
            self.assertEqual(save_effort(self.home, "high"), "high")
            self.assertEqual(get_effort(), "high")
            self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(get_effort(self.home / "another"), "low")
            for bad in (1, True, None, {}, ["low"], "medium", "off", " High"):
                with self.assertRaises(ValueError):
                    save_effort(self.home, bad)
            self.assertEqual(get_effort(), "high")

    def test_reject_bad_storage_and_leave_link_targets_alone(self):
        target = self.home / "other"
        target.write_bytes(b"high\n")
        self.file.symlink_to(target)
        self.assertEqual(get_effort(self.home), "low")
        save_effort(self.home, "low")
        self.assertEqual(target.read_bytes(), b"high\n")
        self.assertFalse(self.file.is_symlink())
        self.file.write_bytes(b"high\nextra")
        self.assertEqual(get_effort(self.home), "low")
        self.file.unlink()
        os.mkfifo(self.file)
        self.assertEqual(get_effort(self.home), "low")

    def test_failed_update_keeps_previous_level(self):
        save_effort(self.home, "high")
        with (
            patch("jarvis.reasoning.os.replace", side_effect=OSError),
            self.assertRaises(ValueError),
        ):
            save_effort(self.home, "low")
        self.assertEqual(get_effort(self.home), "high")
        self.assertEqual(list(self.home.iterdir()), [self.file])

    def test_parallel_writes_are_atomic(self):
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda level: save_effort(self.home, level), ["low", "high"] * 8))
        self.assertIn(self.file.read_bytes(), [b"low\n", b"high\n"])
        self.assertEqual(list(self.home.iterdir()), [self.file])
