"""Checks only ever receive one chosen synthetic file in a disposable sandbox."""

import json
import unittest
from unittest.mock import patch

import test_release

from jarvis import build_verify
from jarvis.sandbox import CommandSandbox


class ManualCheck(unittest.TestCase):
    def setUp(self):
        self.fixture = f = test_release.WebTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.addCleanup(f.tearDown)
        self.request = f.request
        self.file = f.workspace / "count (1).py"
        self.file.write_text("raise Exception('should never run')")
        (f.workspace / "private.txt").write_text("not for compiler")
        self.plan_path = "/api/builds/check-plan"
        self.run_path = "/api/builds/check"
        self.key = self.current()

    def current(self):
        return json.loads(self.request("/api/builds")[1])["builds"][0]["id"]

    def plan(self):
        code, raw, _ = self.request(self.plan_path, {"id": self.current()})
        self.assertEqual(code, 200, raw)
        return json.loads(raw)

    @staticmethod
    def confirm(plan):
        return dict(token=plan["token"], digest=plan["digest"], confirm=True)

    def test_browser_requires_exact_choice_and_confirmation(self):
        auth = {"Authorization": "Bearer " + self.fixture.app.agent_token}
        with patch("jarvis.build_verify._compile") as run:
            for header in (
                auth,
                {"Origin": "https://example.org"},
                {"Sec-Fetch-Site": "cross-site"},
            ):
                self.assertEqual(self.request(self.plan_path, {"id": self.key}, header)[0], 403)
                self.assertEqual(self.request(self.run_path, {}, header)[0], 403)
            for body in ({"id": str(self.file)}, {"id": None}, {"id": self.key, "argv": ["ls"]}):
                self.assertEqual(self.request(self.plan_path, body)[0], 400)
            self.assertEqual(self.request(self.plan_path)[0], 404)
            plan = self.plan()
            self.assertNotIn("never run", str(plan))
            self.assertEqual(plan["argv"], ["python3", "-I", "-S", "-m", "py_compile", "source.py"])
            confirm = self.confirm(plan)
            for bad in ({"argv": []}, {"confirm": 1}, {"confirm": False}, {"digest": "wrong"}, {}):
                self.assertEqual(self.request(self.run_path, confirm | bad)[0], 400)
            run.assert_not_called()

    def test_check_verified_single_file_and_no_replay(self):
        confirm = self.confirm(self.plan())

        def inspect(sandbox, argv, **kwargs):
            self.assertEqual(argv, ["python3", "-I", "-S", "-m", "py_compile", "source.py"])
            self.assertEqual([p.name for p in sandbox.workspace.root.iterdir()], ["source.py"])
            self.assertEqual(
                (sandbox.workspace.root / "source.py").read_bytes(), self.file.read_bytes()
            )
            self.assertEqual(list(kwargs["expected_files"]), ["source.py"])
            return {"returncode": 0, "stopped": None, "output": "test\u202e"}

        with patch.object(CommandSandbox, "run", inspect):
            code, data, _ = self.request(self.run_path, confirm)
        self.assertEqual(code, 200, data)
        self.assertTrue(json.loads(data)["success"])
        self.assertEqual(json.loads(data)["output"], "test\\u202e")
        self.assertEqual(self.request(self.run_path, confirm)[0], 400)
        self.assertTrue(self.plan()["previous"])
        log = self.fixture.db.recent_audit()[0]
        self.assertEqual(log["tool_name"], "build_compile")
        self.assertNotIn(self.file.name, str(log))
        self.assertNotIn("never run", str(log))
        self.assertNotIn("test", str(log["result_preview"]))

    def test_permission_expiry_or_file_replacement_invalidates_approval(self):
        with patch.object(build_verify, "_compile") as run:
            plan = self.plan()
            self.fixture.tools.policy = "read-only"
            self.assertEqual(self.request(self.plan_path, {"id": self.key})[0], 403)
            self.assertEqual(self.request(self.run_path, self.confirm(plan))[0], 403)
            self.fixture.tools.policy = "ask"
            plan = self.plan()
            self.file.write_text("print(2)")
            self.assertEqual(self.request(self.run_path, self.confirm(plan))[0], 400)
            plan = self.plan()
            v = self.fixture.app.build_verifier
            v.pending[plan["token"]] = (0, v.pending[plan["token"]][1])
            self.assertEqual(self.request(self.run_path, self.confirm(plan))[0], 400)
            plan = self.plan()
            self.file.unlink()
            self.file.symlink_to(self.fixture.workspace / "private.txt")
            self.assertEqual(self.request(self.run_path, self.confirm(plan))[0], 400)
            run.assert_not_called()

    def test_concurrent_change_is_never_reported_as_success(self):
        def alter(*args):
            self.file.write_text("changed")
            return {"returncode": 0, "stopped": None, "output": ""}

        with patch.object(build_verify, "_compile", alter):
            code, raw, _ = self.request(self.run_path, self.confirm(self.plan()))
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(raw)["stale"])
        self.assertFalse(json.loads(raw)["success"])
        self.assertIsNone(self.plan()["previous"])

    def test_other_formats_and_oversize_rejected(self):
        self.file.write_bytes(b"x" * (512 * 1024 + 1))
        self.assertEqual(self.request(self.plan_path, {"id": self.current()})[0], 400)
        self.file.rename(self.file.with_suffix(".html"))
        self.assertEqual(self.request(self.plan_path, {"id": self.current()})[0], 400)

    def test_missing_rust_compiler_explained(self):
        self.file = self.file.rename(self.file.with_suffix(".rs"))
        with patch.object(self.fixture.tools, "ALLOWED_COMMANDS", {"python3"}):
            code, body, _ = self.request(self.plan_path, {"id": self.current()})
        self.assertEqual(code, 400)
        self.assertIn("Rust compiler is unavailable", body.decode())

    def test_real_compile_only_and_bad_syntax(self):
        if not self.fixture.tools.sandbox.doctor()[0]:
            self.skipTest("Requires working command isolation")
        for code, expected in [
            ("raise Exception('do not execute')", True),
            ("def broken(:", False),
        ]:
            self.file.write_text(code)
            status, data, _ = self.request(self.run_path, self.confirm(self.plan()))
            self.assertEqual(status, 200, data)
            self.assertEqual(json.loads(data)["success"], expected, data)
            self.assertEqual(self.file.read_text(), code)
            self.assertFalse((self.fixture.workspace / "__pycache__").exists())

    def test_real_rust_compile_only(self):
        if (
            not self.fixture.tools.sandbox.doctor()[0]
            or "rustc" not in self.fixture.tools.ALLOWED_COMMANDS
        ):
            self.skipTest("Requires Rust in the local sandbox")
        self.file = self.file.rename(self.file.with_suffix(".rs"))
        self.file.write_text('fn main(){ panic!("never run"); }')
        plan = self.plan()
        self.assertEqual(plan["argv"], ["rustc", "main.rs"])
        status, data, _ = self.request(self.run_path, self.confirm(plan))
        self.assertEqual(status, 200, data)
        self.assertTrue(json.loads(data)["success"], data)
        self.assertFalse((self.fixture.workspace / "checked").exists())
