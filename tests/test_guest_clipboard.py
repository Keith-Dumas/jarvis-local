"""Synthetic manager and clipboard only. No contact with the installed manager."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location(
    "guest_clipboard", Path(__file__).parents[1] / "scripts/guest_clipboard.py"
)
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)
SYNTHETIC = "sample-for-testing-only"


class PasswordReadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / ".config").mkdir(mode=0o700)
        self.source = self.home / "Desktop/model-chat/manage.py"
        self.source.parent.mkdir(parents=True, mode=0o700)
        self.source.write_text(
            "from pathlib import Path\nCONFIG = Path.home()/'.config/model-chat'\n"
            f"def password(): return {SYNTHETIC!r}\n"
        )
        self.source.chmod(0o600)
        self.enterContext(patch.object(Path, "home", return_value=self.home))

    def test_owner_source(self):
        self.assertEqual(helper.current_password(), SYNTHETIC)
        self.source.write_text(
            "from pathlib import Path\nCONFIG=Path.home()/'.config/model-chat'\ndef password(): return 'short'\n"
        )
        with self.assertRaises(ValueError):
            helper.current_password()

    def test_no_other_config(self):
        self.source.write_text("CONFIG='unexpected'\ndef password(): raise AssertionError\n")
        with self.assertRaises(PermissionError):
            helper.current_password()

    def test_group_writable_or_shared_source_rejected(self):
        for target in (
            self.source,
            self.source.parent,
            self.home / ".config",
            self.home / "Desktop",
            self.home,
        ):
            before = target.stat().st_mode
            target.chmod(before | 0o020)
            with self.assertRaises(PermissionError):
                helper.current_password()
            target.chmod(before)
        (self.home / "second-file").hardlink_to(self.source)
        with self.assertRaises(PermissionError):
            helper.current_password()

    def test_link_refusal(self):
        other = self.home / "other.py"
        self.source.rename(other)
        self.source.symlink_to(other)
        with self.assertRaises(OSError):
            helper.current_password()


class ClipboardTests(unittest.TestCase):
    def setUp(self):
        self.provider = object()
        self.clip = Mock()
        self.clip.set_content.return_value = True
        self.clip.is_local.return_value = True
        self.clip.get_content.return_value = self.provider
        self.lease = helper.ClipboardLease(self.clip)

    def test_clear_only_current_owner(self):
        self.assertEqual(helper.DURATION_MS, 60_000)
        self.assertTrue(self.lease.claim(self.provider))
        self.lease.release()
        self.clip.set_content.assert_called_with(None)
        self.lease.release()
        self.assertEqual(self.clip.set_content.call_count, 2)

    def test_never_clear_replacement(self):
        for local, new in [(False, self.provider), (True, object()), (False, None)]:
            self.clip.is_local.return_value = True
            self.clip.get_content.return_value = self.provider
            self.assertTrue(self.lease.claim(self.provider))
            self.clip.reset_mock()
            self.clip.is_local.return_value = local
            self.clip.get_content.return_value = new
            self.lease.release()
            self.clip.set_content.assert_not_called()
            self.clip.read_text_async.assert_not_called()

    def test_declined_ownership(self):
        self.clip.set_content.return_value = False
        self.assertFalse(self.lease.claim(self.provider))
        self.lease.release()
        self.clip.set_content.assert_called_once_with(self.provider)
