"""Exercise real HTTP guards with synthetic tokens and no desktop, service or account access."""

import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import test_release

from jarvis import desktop_hub as hub
from jarvis.web import Handler

CONTROLS = ("ask", "status", "start", "stop", "password", "copy-password", "sessions")
GUEST = "SyntheticOnly-Example"
LINK = "https://guest.example.invalid"


def status(state, ready=True):
    return {"state": state, "password_set": ready, "url": LINK, "permanent": True, "problem": ""}


class OwnerControls(unittest.TestCase):
    request = test_release.WebTests.request

    def setUp(self):
        # Just the request handler. No real WebApp, background monitors or file-backed tokens.
        self.app = Mock(token="synthetic-owner-key", agent_token="synthetic-agent-key")
        self.app.agent.tools.policy = "ask"
        self.manager = self.enterContext(patch.object(hub, "_manager"))
        self.desktop = self.enterContext(patch.object(hub, "_desktop", return_value={"ok": True}))
        self.mgr = self.manager.return_value
        self.mgr.service.return_value = "inactive"
        self.mgr.password.return_value = GUEST
        self.mgr.links.return_value = SimpleNamespace(primary=LINK, permanent=LINK, error="")
        self.mgr.password_revision.return_value = (9, 8, 7)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.app = self.app
        self.server.origin = f"http://127.0.0.1:{self.server.server_port}"
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def send(self, action, body=None, *, code=200, headers=None, get=False):
        actual, raw, response = self.request(
            "/api/desktop/" + action, None if get else ({} if body is None else body), headers
        )
        self.assertEqual(actual, code, raw)
        self.assertEqual(response["Cache-Control"], "no-store")
        for value in (GUEST, self.app.token, self.app.agent_token):
            self.assertNotIn(value.encode(), raw)
        data = json.loads(raw)
        if code != 200:
            self.assertEqual(data.keys(), {"error"})
        return data

    def test_requires_owner_post_without_query_and_same_origin(self):
        for action in CONTROLS:
            with self.subTest(action=action):
                for headers in (
                    {"Authorization": ""},
                    {"Authorization": "Bearer " + self.app.agent_token},
                    {"Origin": "https://foreign.example.invalid"},
                    {"Sec-Fetch-Site": "cross-site"},
                ):
                    self.send(action, code=403, headers=headers)
                self.send(action, code=403, get=True)
                self.send(action + "?test=1", code=403)
        self.manager.assert_not_called()
        self.desktop.assert_not_called()

    def test_rejects_read_only_and_scoped_clients_even_if_the_route_is_later_scoped(self):
        self.app.agent.tools.policy = "read-only"
        for action in CONTROLS:
            self.send(action, code=403)
        self.app.agent.tools.policy = "ask"
        handler = SimpleNamespace(server=self.server, agent_client=True, path="/api/desktop/status")
        with self.assertRaises(PermissionError):
            hub.route(handler, "POST", handler.path)
        self.manager.assert_not_called()
        self.desktop.assert_not_called()

    def test_exact_fields_and_size_limit_are_checked_before_any_action(self):
        for action in CONTROLS:
            payload = {"command": "ignored"}
            if action == "password":
                payload["password"] = GUEST
            self.send(action, payload, code=400)
        self.send("password", {}, code=400)
        self.send("password", {"password": "x" * 512}, code=400)
        self.send("start", [], code=400)
        self.send("start/extra", code=400)
        self.send("arbitrary", code=400)
        self.manager.assert_not_called()
        self.desktop.assert_not_called()

    def test_invalid_password_permissions_never_hide_the_stop_button(self):
        self.mgr.service.side_effect = ["active", "active", True, "inactive"]
        self.mgr.password_revision.side_effect = PermissionError(GUEST)
        self.assertEqual(self.send("status"), dict(status("active", False), password_error=True))
        self.assertEqual(self.send("stop"), dict(status("inactive", False), password_error=True))
        self.mgr.password.assert_not_called()

    def test_status_is_metadata_only(self):
        self.assertEqual(self.send("status"), status("inactive"))
        self.mgr.password_revision.side_effect = FileNotFoundError
        self.mgr.links.return_value = SimpleNamespace(primary=None, permanent=None, error="Waiting")
        expected = dict(status("inactive", False), url="", permanent=False, problem="Waiting")
        self.assertEqual(self.send("status"), expected)
        self.mgr.password.assert_not_called()
        self.mgr.active_chats.assert_not_called()

    def test_start_and_stop_read_back_the_actual_state(self):
        self.mgr.service.side_effect = ["inactive", True, "activating", "active", True, "inactive"]
        self.assertEqual(self.send("start"), status("activating"))
        self.assertEqual(self.send("stop"), status("inactive"))
        self.assertEqual(
            self.mgr.service.call_args_list,
            [
                call("is-active"),
                call("start"),
                call("is-active"),
                call("is-active"),
                call("stop"),
                call("is-active"),
            ],
        )
        self.mgr.password.assert_called_once_with()
        self.assertEqual(self.mgr.links.call_args_list, [call("activating"), call("inactive")])

    def test_start_requires_configured_password_and_service_errors_fail_closed(self):
        self.mgr.password.side_effect = FileNotFoundError(GUEST)
        self.send("start", code=400)
        self.mgr.service.assert_called_once_with("is-active")
        self.mgr.password.side_effect = None
        self.mgr.service.side_effect = ["failed", False, "active", False]
        self.send("start", code=400)
        self.send("stop", code=400)
        self.mgr.links.assert_not_called()

    def test_changes_blocked_until_stopped_and_confirmed(self):
        for state in ("active", "activating", "deactivating", "unknown"):
            with self.subTest(state=state):
                self.mgr.service.return_value = state
                self.send("start", code=400)
                self.send("password", {"password": GUEST}, code=400)
        self.assertEqual(self.mgr.service.call_args_list, [call("is-active")] * 8)
        self.mgr.password.assert_not_called()
        self.mgr.change.assert_not_called()

    def test_rotation_rejects_nontext_unicode_and_reuse_of_owner_or_agent_token(self):
        for value in (
            None,
            1,
            False,
            [],
            {},
            "é" + GUEST,
            GUEST + self.app.token,
            self.app.agent_token + GUEST,
        ):
            self.send("password", {"password": value}, code=400)
        self.mgr.change.assert_not_called()
        self.mgr.change.side_effect = ValueError(GUEST)
        self.send("password", {"password": GUEST}, code=400)
        self.mgr.change.side_effect = None
        self.assertEqual(self.send("password", {"password": GUEST}), status("inactive"))
        self.assertEqual(self.mgr.change.call_args_list, [call(GUEST), call(GUEST)])
        self.mgr.password.assert_not_called()

    def test_only_one_change_at_a_time_status_still_works(self):
        with hub._CONTROL:
            for action in ("start", "stop", "password"):
                self.send(action, {"password": GUEST} if action == "password" else {}, code=400)
            self.assertEqual(self.send("status"), status("inactive"))
        self.mgr.service.assert_called_once_with("is-active")
        self.mgr.change.assert_not_called()

    def test_ask_needs_no_guest_site_copy_needs_a_configured_password(self):
        self.assertEqual(self.send("ask"), {"ok": True})
        self.manager.assert_not_called()
        self.assertEqual(self.send("copy-password"), {"ok": True})
        self.mgr.password_revision.assert_called_once_with()
        self.mgr.password_revision.side_effect = FileNotFoundError(GUEST)
        self.send("copy-password", code=400)
        self.assertEqual(self.desktop.call_args_list, [call("ask"), call("copy-password")])
        self.mgr.password.assert_not_called()

    def test_sessions_are_fresh_and_only_requested_while_active(self):
        self.assertEqual(self.send("sessions"), {"sessions": []})
        self.mgr.active_chats.assert_not_called()
        self.mgr.service.return_value = "active"
        session = dict(
            id="1234567890abcdef",
            model="laptop",
            status="Ready",
            age_s=7,
            messages=[{"role": "user", "content": "synthetic sample"}],
        )
        self.mgr.active_chats.side_effect = [{session["id"]: session}, {}]
        self.assertEqual(self.send("sessions"), {"sessions": [session]})
        self.assertEqual(self.send("sessions"), {"sessions": []})
        self.assertEqual(self.mgr.active_chats.call_count, 2)
        for invocation in self.mgr.active_chats.call_args_list:
            (event,) = invocation.args
            self.assertIsInstance(event, threading.Event)
            self.assertFalse(event.is_set())

    def test_host_errors_never_return_exception_details(self):
        for failure in (
            ImportError(GUEST),
            PermissionError(GUEST),
            subprocess.TimeoutExpired(GUEST, 5),
        ):
            self.manager.side_effect = failure
            self.send("status", code=400)


class InstalledHelpers(unittest.TestCase):
    def test_controller_loads_only_from_trusted_install_under_synthetic_home(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(hub.Path, "home", return_value=Path(folder).resolve()),
        ):
            # Use the uncached implementation so no fake module escapes this test.
            load = hub._manager.__wrapped__
            with self.assertRaisesRegex(ValueError, "not installed"):
                load()
            script = Path(folder).resolve() / "Desktop/model-chat/manage.py"
            script.parent.mkdir(parents=True, mode=0o700)
            script.write_text("name = 'synthetic controller'\n")
            script.chmod(0o620)
            with self.assertRaises(PermissionError):
                load()
            script.chmod(0o600)
            self.assertEqual(load().name, "synthetic controller")

    def test_launch_only_fixed_scripts_with_no_user_arguments_or_stdio(self):
        with (
            patch.object(hub, "_trusted", side_effect=lambda path: path),
            patch.object(hub.subprocess, "run") as run,
        ):
            for action, filename in (
                ("ask", "ask_desktop.py"),
                ("copy-password", "guest_clipboard.py"),
            ):
                path = Path(hub.__file__).resolve().parents[2] / "scripts" / filename
                self.assertEqual(hub._desktop(action), {"ok": True})
                run.assert_called_once_with(
                    [
                        "/usr/bin/systemd-run",
                        "--user",
                        "--quiet",
                        "--collect",
                        "--property=StandardOutput=null",
                        "--property=StandardError=null",
                        "/usr/bin/python3",
                        "-I",
                        "-B",
                        str(path),
                    ],
                    timeout=5,
                    check=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                run.reset_mock()
            with self.assertRaises(KeyError):
                hub._desktop("../untrusted")
            run.assert_not_called()

    def test_permissions_must_cover_file_and_parent_and_exclude_links(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder).resolve() / "fake.py"
            script.touch(mode=0o600)
            self.assertEqual(hub._trusted(script), script)
            for asset in (script, script.parent):
                original = asset.stat().st_mode
                asset.chmod(original | 0o020)
                with self.assertRaises(PermissionError):
                    hub._trusted(script)
                asset.chmod(original)
            with patch.object(hub.os, "getuid", return_value=os.getuid() + 1):
                with self.assertRaises(PermissionError):
                    hub._trusted(script)
            link = script.with_suffix(".link")
            link.symlink_to(script)
            with self.assertRaises(PermissionError):
                hub._trusted(link)
            script.with_suffix(".hard").hardlink_to(script)
            with self.assertRaises(PermissionError):
                hub._trusted(script)
