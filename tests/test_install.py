"""Installation safeguards with a disposable source tree. Never contacts pip."""

import contextlib
import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "installer", Path(__file__).resolve().parents[1] / "install.py"
)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = self.root / ".venv"
        (self.root / "pyproject.toml").write_text('[project]\nname="jarvis-local"\nversion="2.3.0"')
        (self.root / "README.md").touch()
        (self.root / "LICENSE").write_text("Synthetic license")
        (self.root / "src/jarvis/static").mkdir(parents=True)
        (self.root / "src/jarvis/__init__.py").touch()
        (self.root / "src/jarvis/static/index.html").touch()
        self.calls = self.enterContext(patch.object(subprocess, "run"))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def test_license_is_staged_and_cannot_be_a_link(self):
        stage = self.root / "stage"
        installer._stage(self.root, stage)
        self.assertEqual((stage / "LICENSE").read_text(), "Synthetic license")
        (self.root / "LICENSE").unlink()
        (self.root / "LICENSE").symlink_to(self.root / "README.md")
        with self.assertRaises(installer.InstallError):
            installer._stage(self.root, stage)

    def test_dry_run_writes_nothing(self):
        before = set(self.root.rglob("*"))
        installer.install(self.root, dry_run=True)
        self.calls.assert_not_called()
        self.assertEqual(set(self.root.rglob("*")), before)

    def test_existing_env_and_dangling_symlink_are_protected(self):
        self.env.mkdir()
        (self.env / "keep").write_text("untouched")
        with self.assertRaises(installer.InstallError):
            installer.install(self.root)
        self.assertEqual((self.env / "keep").read_text(), "untouched")
        self.env.rename(self.root / "prior")
        self.env.symlink_to(self.root / "absent", target_is_directory=True)
        with self.assertRaises(installer.InstallError):
            installer.install(self.root)
        self.calls.assert_not_called()

    def test_missing_venv_or_wheelhouse(self):
        with patch.object(importlib.util, "find_spec", return_value=None):
            with self.assertRaisesRegex(installer.InstallError, "venv"):
                installer.install(self.root)
        with self.assertRaisesRegex(installer.InstallError, "directory"):
            installer.install(self.root, self.root / "absent")
        self.calls.assert_not_called()
        self.assertFalse(self.env.exists())

    def test_isolated_child_environment_and_wheelhouse(self):
        with patch.dict(
            os.environ,
            {"PIP_TARGET": "/ignored", "JARVIS_HOME": "/ignored", "PIP_INDEX_URL": "private"},
        ):
            installer.install(self.root, self.root)
        self.assertEqual(self.env.stat().st_mode & 0o777, 0o700)
        for call in self.calls.call_args_list:
            self.assertEqual(
                call.kwargs["env"].keys() & {"PIP_TARGET", "JARVIS_HOME", "PIP_INDEX_URL"}, set()
            )
            self.assertNotIn("serve", call.args[0])
            self.assertNotIn("init", call.args[0])
        command = self.calls.call_args_list[1].args[0]
        self.assertIn("--no-index", command)
        self.assertIn("--find-links", command)

    def test_failure_does_not_expose_subprocess_details_or_leave_a_broken_environment(self):
        self.calls.side_effect = subprocess.CalledProcessError(2, ["private-token"])
        with self.assertRaises(installer.InstallError) as caught:
            installer.install(self.root)
        self.assertNotIn("private-token", str(caught.exception) + self.out.getvalue())
        self.assertFalse(self.env.exists())

    def test_failure_never_deletes_a_replacement_directory(self):
        def replace(*args, **kwargs):
            self.env.rename(self.root / "reserved")
            self.env.mkdir()
            (self.env / "keep").touch()
            raise OSError("fixture")

        self.calls.side_effect = replace
        with self.assertRaises(installer.InstallError):
            installer.install(self.root)
        self.assertTrue((self.env / "keep").exists())

    def test_linked_source_is_refused_before_creation(self):
        (self.root / "src/jarvis/trap.py").symlink_to(self.root / "README.md")
        with self.assertRaisesRegex(installer.InstallError, "source link"):
            installer.install(self.root)
        self.calls.assert_not_called()
        self.assertFalse(self.env.exists())
