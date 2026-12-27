import os
import stat
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from jarvis.workspace import Workspace


class TestWorkspaceAtomicity(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.workspace = Workspace(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def test_concurrent_saves_one_permission_error(self):
        """Two same-version saves while first is blocked in os.replace: one gets PermissionError."""
        target = self.root / "data.py"
        target.write_text("base")
        original_replace = os.replace
        entered = Event()
        release = Event()

        before = self.workspace.write_target("data.py", True)[0]

        def delayed_replace(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                release.wait(5)
            return original_replace(*args, **kwargs)

        def do_write(content):
            try:
                return Workspace(self.root).write("data.py", content, True, expected=before)
            except PermissionError as exc:
                return f"PermissionError:{exc}"

        with (
            patch("jarvis.workspace.os.replace", delayed_replace),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first = pool.submit(do_write, "first")
            self.assertTrue(entered.wait(5), "First write did not enter os.replace")
            second = pool.submit(do_write, "second")
            try:
                second_result = second.result(timeout=5)
                self.assertIn(
                    "PermissionError",
                    str(second_result),
                    f"Second write should get PermissionError, got {second_result}",
                )
            finally:
                release.set()
            first.result(timeout=5)

        self.assertEqual(target.read_text(), "first")

    def test_child_exit_at_parent_fsync_leaves_one_published_no_temp(self):
        """Child process exiting at parent-directory fsync leaves exactly one readable published name and no temp."""
        (self.root / "data.py").write_text("value = 42")
        real_fsync = os.fsync

        def stop_at_dir(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                os._exit(91)
            real_fsync(fd)

        pid = os.fork()
        if pid == 0:
            try:
                with patch("jarvis.workspace.os.fsync", stop_at_dir):
                    self.workspace.write("helper.py", "from data import value")
                os._exit(92)
            except Exception:
                os._exit(93)

        _, status = os.waitpid(pid, 0)
        self.assertTrue(os.WIFEXITED(status))
        self.assertEqual(os.WEXITSTATUS(status), 91, "Child should exit at parent-directory fsync")

        entries = sorted(p.name for p in self.root.iterdir())
        temps = [n for n in entries if n.startswith(".jarvis-write-")]
        self.assertEqual(temps, [], f"No temp files should remain, found {temps}")
        self.assertIn("helper.py", entries)
        self.assertEqual(len(entries), 2, f"Expected exactly data.py and helper.py, got {entries}")
        content = self.workspace.read("helper.py")["content"]
        self.assertEqual(content, "from data import value")

    def test_swapped_temp_during_fsync_rejected_and_replacement_survives(self):
        """Swapped temporary during fsync must be rejected and replacement temp bytes survive."""
        target = self.root / "draft.py"
        target.write_text("original")
        before = self.workspace.write_target("draft.py", True)[0]
        real_fsync = os.fsync

        def swap_and_fsync(fd):
            real_fsync(fd)
            if stat.S_ISREG(os.fstat(fd).st_mode):
                tmp = next(self.root.glob(".jarvis-write-*"))
                tmp.unlink()
                tmp.write_text("unapproved text")

        with patch("jarvis.workspace.os.fsync", swap_and_fsync):
            with self.assertRaises(PermissionError):
                self.workspace.write("draft.py", "approved", True, expected=before)

        self.assertEqual(target.read_text(), "original")
        temps = list(self.root.glob(".jarvis-write-*"))
        self.assertEqual(len(temps), 1, f"Replacement temp should survive, found {len(temps)}")
        self.assertEqual(temps[0].read_text(), "unapproved text")


if __name__ == "__main__":
    unittest.main()
