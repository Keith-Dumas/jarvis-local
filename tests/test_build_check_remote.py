"""Owner API and approval lifecycle. Temporary projects and a synthetic transport."""

import os
from dataclasses import replace
from unittest.mock import patch

import test_qwen_warm

from jarvis import build_remote

ROUTE = "compute/build-check"
EXAMPLE = "def twice(x): return x * 2\n"
CHECK = """import unittest
from utils import twice
class Check(unittest.TestCase):
    def test_double(self):
        self.assertEqual(twice(2), 4)
"""
FILES = {"demo/utils.py": EXAMPLE, "demo/tests/test_small.py": CHECK}
RESULT = {"status": "passed", "seconds": 0.77, "output": "Synthetic report"}


class RemoteBuildTests(test_qwen_warm.WarmWebFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(
            patch.dict(
                os.environ, JARVIS_BUILD_CHECK="1", JARVIS_HOME=str(self.root), HOME=str(self.root)
            )
        )
        self.enterContext(patch("jarvis.compute._probe", return_value=("unavailable", None)))
        self.client = build_remote._client()
        self.wire = self.enterContext(
            patch.object(
                self.client.transport, "_wire", return_value={"v": 1, "ok": True, "result": RESULT}
            )
        )
        self.monitor = self.app.compute
        for path, source in FILES.items():
            self.write(path, source)

    def write(self, path, source=EXAMPLE):
        target = self.workspace / path
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_text(source)
        return target

    def preview(self, paths=None, mode="test", status=200):
        return self.api(
            ROUTE,
            {"action": "preview", "paths": list(FILES) if paths is None else paths, "mode": mode},
            status,
        )

    def run_check(self, ticket, status=200):
        return self.api(ROUTE, {"action": "run", "ticket": ticket, "confirmed": True}, status)

    def test_manual_metadata_list_and_health(self):
        self.write("token.py")
        self.write(".hidden/test_small.py")
        self.write("demo/venv/script.py")
        self.write("demo/target/old.py")
        self.write("demo/non-py.txt")
        self.write("large.py", " " * (128 * 1024 + 1))
        (self.workspace / "link.py").symlink_to("demo/utils.py")
        (self.workspace / "alias.py").hardlink_to(self.write("duplicate.py"))
        os.mkfifo(self.workspace / "pipe.py")
        with patch.object(self.client, "_selection", side_effect=AssertionError):
            self.assertEqual(self.api("compute")["build_check"], {"blocked": False})
            data = self.api(ROUTE, {"action": "list"})
            self.assertEqual(
                data,
                {"files": sorted(FILES), "workspace": str(self.workspace), "truncated": False},
            )
            self.wire.assert_not_called()
            self.wire.return_value = {"v": 1, "ok": True}
            self.assertEqual(self.api(ROUTE, {"action": "check"}), {"online": True})
            self.assertEqual(self.wire.call_args.args[0], {"v": 1, "op": "health"})

    def test_manual_list_bound(self):
        for i in range(135):
            self.write(f"app{i}.py")
        result = self.api(ROUTE, {"action": "list"})
        self.assertEqual(len(result["files"]), 128)
        self.assertTrue(result["truncated"])
        self.wire.assert_not_called()

    def test_non_python_assets_skip_project_validation(self):
        for name in ("demo/style.css", "demo/art.png", "demo/code.js", "demo/engine"):
            self.write(name)
        self.write("demo/credentials.py")
        self.write("demo/private/secret.py")
        self.write("demo/module.PY")
        protocol = self.client.protocol
        with patch.object(protocol, "validate_path", wraps=protocol.validate_path) as validate:
            data = self.api(ROUTE, {"action": "list"})
        self.assertEqual(data["files"], sorted(FILES))
        paths = {call.args[0] for call in validate.call_args_list}
        self.assertIn("demo/credentials.py", paths)
        self.assertIn("demo/private/sample.py", paths)
        self.assertTrue(all(name.endswith(".py") and "." not in name[:-3] for name in paths))
        self.assertNotIn("demo/engine/sample.py", paths)
        self.wire.assert_not_called()

    def test_approval_for_nested_project_and_receipt(self):
        plan = self.preview()
        self.assertEqual(plan["root"], "demo")
        self.assertEqual(plan["mode"], "test")
        self.assertEqual(plan["bytes"], sum(len(x) for x in FILES.values()))
        self.assertEqual(sorted(FILES), [r["path"] for r in plan["files"]])
        self.assertRegex(plan["digest"], r"^[0-9a-f]{64}$")
        self.assertNotIn("assertEqual", str(plan))
        self.wire.assert_not_called()
        with patch.object(self.app.agent.database, "log_tool") as audit:
            self.assertEqual(self.run_check(plan["ticket"]), RESULT)
            self.run_check(plan["ticket"], 400)
            self.wire.assert_called_once()
            self.assertEqual(
                self.wire.call_args.args[0],
                {
                    "v": 1,
                    "op": "test",
                    "files": {"utils.py": EXAMPLE, "tests/test_small.py": CHECK},
                },
            )
            audit.assert_called_once_with(
                "build_remote",
                {"mode": "test", "files": 2, "digest": plan["digest"]},
                True,
                True,
                "passed",
            )

    def test_top_level_and_src_roots(self):
        self.write("main.py")
        self.assertEqual(self.preview(["main.py"], "compile")["root"], ".")
        self.write("demo/src/module.py")
        plan = self.preview(["demo/src/module.py"], "compile")
        self.assertEqual(plan["root"], "demo")
        self.run_check(plan["ticket"])
        self.assertEqual(self.wire.call_args.args[0]["files"], {"src/module.py": EXAMPLE})

    def test_operator_only_opt_in_and_policy(self):
        key = "/api/" + ROUTE
        self.api(ROUTE, None, 403)
        for token in (self.app.agent_token, "bad"):
            status, *_ = self.request(key, {"action": "list"}, {"Authorization": "Bearer " + token})
            self.assertEqual(status, 403)
        self.api(ROUTE + "?x=1", {"action": "list"}, 400)
        with patch.dict(os.environ, JARVIS_BUILD_CHECK="0"):
            self.assertNotIn("build_check", self.api("compute"))
            self.api(ROUTE, {"action": "list"}, 403)
        with patch.object(self.app.agent.tools, "policy", "read-only"):
            self.assertTrue(self.api("compute")["build_check"]["blocked"])
            self.api(ROUTE, {"action": "check"}, 403)
            self.preview(status=403)
        self.wire.assert_not_called()

    def test_schema_and_explicit_confirmation(self):
        ticket = self.preview()["ticket"]
        for body in (
            {"action": "list", "workspace": "/"},
            {"action": "check", "command": "custom"},
            {"action": "preview", "paths": list(FILES)},
            {"action": "preview", "paths": list(FILES), "mode": "exec"},
            {"action": "run", "ticket": ticket, "confirmed": 1},
            {"action": "run", "ticket": ticket, "confirmed": "true"},
            {"action": "run", "ticket": ticket, "confirmed": True, "paths": ["other.py"]},
            {"action": "run", "ticket": ticket, "confirmed": True, "mode": "compile"},
            {"action": "run", "ticket": [], "confirmed": True},
            {"action": "run", "ticket": "0" * 48, "confirmed": True},
        ):
            self.api(ROUTE, body, 400)
        self.wire.assert_not_called()

    def test_deny_sensitive_content_and_forged_paths_before_dispatch(self):
        for name, source in (
            ("private.py", "pass"),
            ("invalid.py", "password='synthetic'"),
            ("x.py", self.app.token),
            ("y.py", self.app.agent_token),
            ("empty.py", "x\x00"),
        ):
            self.write(name, source)
            self.preview([name], "compile", 400)
        for paths in ([], ["/absolute.py"], ["../app.py"], [3], "app.py", ["demo/utils.py"] * 2):
            self.preview(paths, "compile", 400)
        self.write("nested_inbox/module.py")
        with patch.object(
            self.app.agent,
            "settings",
            replace(self.settings, import_inbox=self.workspace / "nested_inbox"),
        ):
            self.assertNotIn("nested_inbox/module.py", self.api(ROUTE, {"action": "list"})["files"])
            self.preview(["nested_inbox/module.py"], "compile", 403)
        self.wire.assert_not_called()

    def test_ticket_expiry_changed_file_and_link_substitution(self):
        ticket = self.preview()["ticket"]
        pending = self.monitor.build_checks.pending
        pending[ticket] = (0, *pending[ticket][1:])
        self.run_check(ticket, 400)
        ticket = self.preview()["ticket"]
        self.write("demo/utils.py", "pass")
        self.run_check(ticket, 400)
        self.write("demo/utils.py")
        self.run_check(ticket, 400)
        ticket = self.preview()["ticket"]
        (self.workspace / "demo").rename(self.workspace / "original")
        (self.workspace / "demo").symlink_to(self.workspace / "original")
        self.run_check(ticket, 400)
        self.wire.assert_not_called()

    def test_stop_reset_and_pause_resume_revoke_tickets(self):
        first = self.preview()["ticket"]
        self.app.team.pause_remote(True)
        self.assertTrue(self.api("compute")["build_check"]["blocked"])
        self.api(ROUTE, {"action": "list"}, 403)
        self.run_check(first, 403)
        self.app.team.pause_remote(False)
        self.run_check(first, 400)
        second = self.preview()["ticket"]
        self.monitor.change("stop")
        self.api(ROUTE, {"action": "check"}, 403)
        self.run_check(second, 403)
        self.monitor.change("reset")
        self.run_check(second, 400)
        self.wire.assert_not_called()

    def test_inflight_revocation_rejects_late_answer(self):
        def response(payload, cancel, timeout, *, build):
            self.assertTrue(build)
            self.app.team.pause_remote(True)
            self.app.team.pause_remote(False)
            self.assertTrue(cancel.is_set())
            return {"v": 1, "ok": True, "result": RESULT}

        self.wire.side_effect = response
        ticket = self.preview()["ticket"]
        self.run_check(ticket, 400)
        self.run_check(ticket, 400)
        self.wire.assert_called_once()

    def test_inflight_edit_or_removal_discards_outdated_verdict(self):
        for remove in (False, True):
            with self.subTest(remove=remove):
                entry = self.write("demo/utils.py")

                def response(payload, cancel, timeout, *, build):
                    if remove:
                        entry.unlink()
                    else:
                        entry.write_text(EXAMPLE.replace("2", "3"))
                    return {"v": 1, "ok": True, "result": RESULT}

                self.wire.reset_mock()
                self.wire.side_effect = response
                ticket = self.preview()["ticket"]
                with patch.object(self.app.agent.database, "log_tool") as audit:
                    stale = self.run_check(ticket, 400)
                self.assertIn("project changed", stale["error"].lower())
                self.assertNotIn(RESULT["output"], str(stale))
                self.assertFalse(audit.call_args.args[3])
                self.assertEqual(audit.call_args.args[4], "Project changed during check")
                self.run_check(ticket, 400)
                self.wire.assert_called_once()
