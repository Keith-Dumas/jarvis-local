import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.workspace import Workspace


class TestOverlayWorkspace(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws = Workspace(self.root)
        self.file = self.root / "a.txt"
        self.file.write_text("hello")
        self.info = self.file.lstat()
        self.fake_dev = self.info.st_dev + 1

    def tearDown(self):
        self._tmp.cleanup()

    def test_true_overlay_fallback(self):
        self.assertTrue(self.ws.same_mount_entry(self.file, self.info, self.fake_dev))

    def test_symlink_rejected(self):
        link = self.root / "link.txt"
        link.symlink_to(self.file)
        info = link.lstat()
        self.assertFalse(self.ws.same_mount_entry(link, info, self.fake_dev))

    def test_hardlink_rejected(self):
        other = self.root / "b.txt"
        os.link(self.file, other)
        info = self.file.lstat()
        self.assertFalse(self.ws.same_mount_entry(self.file, info, self.fake_dev))

    def test_deleted_file(self):
        gone = self.root / "gone.txt"
        gone.write_text("x")
        info = gone.lstat()
        gone.unlink()
        self.assertFalse(self.ws.same_mount_entry(gone, info, self.fake_dev))

    def test_replaced_inode(self):
        original = self.root / "orig.txt"
        original.write_text("original")
        replacement = self.root / "repl.txt"
        replacement.write_text("replacement")
        info = original.lstat()
        os.replace(replacement, original)
        self.assertFalse(self.ws.same_mount_entry(original, info, self.fake_dev))

    def test_permission_denied(self):
        with patch.object(self.ws, "opened", side_effect=PermissionError):
            self.assertFalse(self.ws.same_mount_entry(self.file, self.info, self.fake_dev))

    def test_subdirectory(self):
        sub = self.root / "sub"
        sub.mkdir()
        info = sub.lstat()
        self.assertFalse(self.ws.same_mount_entry(sub, info, self.fake_dev))

    def test_fast_path_same_device(self):
        self.assertTrue(self.ws.same_mount_entry(self.file, self.info, self.info.st_dev))
