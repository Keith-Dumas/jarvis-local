"""Offline Rust checks with disposable workspaces and no model calls."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from jarvis.sandbox import CommandSandbox
from jarvis.tools import ToolExecutor
from jarvis.workspace import Workspace


class RustCheckTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root = self.home / "workspace"
        root.mkdir()
        self.workspace = Workspace(root)
        self.sandbox = CommandSandbox(self.workspace)

    def test_only_one_relative_entry_point(self):
        for path in ("main.rs", "demo/src/main.rs", "./new game.rs"):
            self.sandbox.validate_rust(["rustc", path])
        for tail in (
            [],
            ["-o", "other", "main.rs"],
            ["--extern=foo.rs"],
            ["./@flags.rs"],
            ["/tmp/main.rs"],
            ["src/../main.rs"],
            ["Cargo.toml"],
            ["main\n.rs"],
        ):
            with self.subTest(tail=tail), self.assertRaises(ValueError):
                self.sandbox.validate_rust(["rustc", *tail])

    def test_private_toolchain_must_be_pinned_without_symlinks(self):
        root = self.home / ".local/share/jarvis-rust"
        root.mkdir(mode=0o700, parents=True)
        (root / "bin").mkdir(mode=0o700)
        (root / "lib").mkdir(mode=0o700)
        binary = root / "bin/rustc"
        binary.touch(mode=0o500)
        access = os.access

        def check_access(path, mode):
            if path == "/usr/bin/gcc":
                return True
            return path != "/usr/bin/rustc" and access(path, mode)

        with (
            patch.object(Path, "home", return_value=self.home),
            patch.object(os, "access", side_effect=check_access),
        ):
            self.assertTrue(self.sandbox.rust_available())
            root.chmod(0o755)
            self.assertFalse(self.sandbox.rust_available())
            root.chmod(0o700)
            target = binary.rename(self.home / "outside")
            binary.symlink_to(target)
            self.assertFalse(self.sandbox.rust_available())
            binary.unlink()
            target.rename(binary)
            moved = root.rename(self.home / "elsewhere")
            root.symlink_to(moved)
            self.assertFalse(self.sandbox.rust_available())

    def test_invalid_disabled_and_denied_checks_cannot_start(self):
        approval = Mock(return_value=False)
        args = {"argv": ["rustc", "main.rs"]}
        with (
            patch.object(CommandSandbox, "run") as run,
            patch.object(CommandSandbox, "rust_available", return_value=True) as available,
        ):
            for policy, ready, argv in (
                ("ask", True, ["rustc", "--extern=other.rs"]),
                ("ask", False, args["argv"]),
                ("read-only", True, args["argv"]),
                ("ask", True, args["argv"]),
            ):
                available.return_value = ready
                tools = ToolExecutor(self.workspace.root, Mock(), Mock(), policy)
                if policy == "ask":
                    self.assertEqual("rustc" in tools.ALLOWED_COMMANDS, ready)
                result = tools.execute("run_command", {"argv": argv}, approval)
                self.assertFalse(json.loads(result)["ok"])
                tools.database.log_tool.assert_called_once()
            approval.assert_called_once_with("run_command", args)
            run.assert_not_called()

    def test_compile_link_and_diagnostics_without_execution_or_persistence(self):
        ready, reason = self.sandbox.doctor()
        if not ready:
            self.skipTest(reason)
        if not self.sandbox.rust_available():
            self.skipTest("No isolated Rust toolchain installed")
        self.workspace.write("demo/main.rs", 'fn main() { panic!("must never run") }')
        approval = Mock(return_value=True)
        tools = ToolExecutor(self.workspace.root, Mock(), Mock())
        args = {"argv": ["rustc", "main.rs"], "cwd": "demo"}
        result = json.loads(tools.execute("run_command", args, approval))
        approval.assert_called_once_with("run_command", args)
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["result"]["persistent_changes"])
        self.assertIn("never run", result["result"]["operation"])
        self.assertEqual([p.name for p in (self.workspace.root / "demo").iterdir()], ["main.rs"])
        self.workspace.write("demo/main.rs", 'fn main() { let x: i32 = "bad"; }', overwrite=True)
        failure = self.sandbox.run(["rustc", "demo/main.rs"])
        self.assertNotEqual(failure["returncode"], 0)
        self.assertIn("E0308", failure["output"])
        unrelated = self.sandbox.run(["python3", "-c", "import os; print(os.path.exists('/rust'))"])
        self.assertEqual(unrelated["output"].strip(), "False")
