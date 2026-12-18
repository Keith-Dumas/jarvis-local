"""Desktop launcher tests with temporary keys and no browser, network or service."""

import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock, call, patch
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("jarvis_launcher", ROOT / "scripts/launch.py")
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


def reply(status=403, data=None, server="JarvisLocal Python/3"):
    response = Mock(status=status)
    response.getheader.return_value = server
    if data is None:
        data = {"error": "Authentication required"}
    response.read.return_value = json.dumps(data).encode()
    return response


def result(output="", code=0, errors=""):
    return subprocess.CompletedProcess([], code, output, errors)


class DesktopLauncherTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.root)}, clear=True))
        self.settings = launcher.Settings.from_env()
        self.settings.home.mkdir(parents=True)
        self.key = self.settings.home / "web-token"
        self.token = "synthetic-private-" + "x" * 25
        self.key.write_text(self.token + "\n")
        self.key.chmod(0o600)
        self.workspace = {"version": "1.0.0", "workspace": str(self.settings.workspace)}
        self.http = self.enterContext(patch.object(launcher.http.client, "HTTPConnection"))
        self.connection = self.http.return_value
        self.browser = self.enterContext(patch.object(launcher.webbrowser, "open"))
        self.cmd = self.enterContext(patch.object(launcher.subprocess, "run"))
        self.cli = self.enterContext(patch.object(launcher, "main"))
        self.enterContext(patch.object(launcher.time, "sleep"))

    def test_verify_before_authentication_and_open_only_the_local_fragment(self):
        os.environ["http_proxy"] = "http://127.0.0.1:1"
        self.connection.getresponse.side_effect = [reply(), reply(200, self.workspace)]
        self.assertEqual(launcher.desktop(), 0)
        self.assertEqual(
            self.http.call_args_list,
            [call("127.0.0.1", 8765, timeout=2), call("127.0.0.1", 8765, timeout=6)],
        )
        self.assertEqual(
            self.connection.request.call_args_list,
            [
                call("GET", "/api/status", headers={}),
                call("GET", "/api/status", headers={"Authorization": "Bearer " + self.token}),
            ],
        )
        self.assertEqual(self.connection.close.call_count, 2)
        self.browser.assert_called_once_with("http://127.0.0.1:8765/#token=" + self.token)
        self.cli.assert_not_called()
        self.cmd.assert_not_called()

    def test_redirect_wrong_banner_or_unrelated_403_never_gets_a_key(self):
        for response in (
            reply(307),
            reply(200),
            reply(403, server="JarvisLocalFake"),
            reply(403, {"error": "Unexpected"}),
        ):
            with self.subTest(response=response):
                self.connection.reset_mock()
                self.connection.getresponse.return_value = response
                with self.assertRaises(launcher.LaunchError):
                    launcher.launch()
                self.connection.request.assert_called_once_with("GET", "/api/status", headers={})
        self.browser.assert_not_called()
        self.cmd.assert_not_called()
        self.cli.assert_not_called()

    def test_invalid_status_does_not_open_or_spawn(self):
        for response in (
            reply(),
            reply(302),
            reply(200, []),
            reply(200, {"workspace": self.workspace["workspace"]}),
            reply(200, {**self.workspace, "version": True}),
            reply(200, {**self.workspace, "workspace": "/different"}),
            reply(200, self.workspace, server="Different"),
        ):
            self.connection.getresponse.side_effect = [reply(), response]
            with self.assertRaises(launcher.LaunchError):
                launcher.launch()
        self.browser.assert_not_called()
        self.cli.assert_not_called()
        self.cmd.assert_not_called()

    def test_insecure_files_never_send_a_token_or_get_repaired(self):
        self.connection.getresponse.return_value = reply()
        for raw in ["short", "x" * 257, self.token + "\nextra", self.token + "#fragment"]:
            self.key.write_text(raw)
            with self.assertRaises(launcher.LaunchError):
                launcher.launch()
            self.assertEqual(self.key.read_text(), raw)
        self.key.write_text(self.token)
        self.key.chmod(0o644)
        with self.assertRaises(launcher.LaunchError):
            launcher.launch()
        self.assertEqual(self.key.stat().st_mode & 0o777, 0o644)
        self.key.chmod(0o600)
        with patch.object(launcher.os, "getuid", return_value=self.key.stat().st_uid + 1):
            with self.assertRaises(launcher.LaunchError):
                launcher.launch()
        second = self.root / "second"
        second.hardlink_to(self.key)
        with self.assertRaises(launcher.LaunchError):
            launcher.launch()
        self.key.unlink()
        self.key.symlink_to(second)
        with self.assertRaises(launcher.LaunchError):
            launcher.launch()
        self.key.unlink()
        os.mkfifo(self.key)
        with self.assertRaises(launcher.LaunchError):
            launcher.launch()
        self.key.unlink()
        with self.assertRaises(launcher.LaunchError):
            launcher.launch()
        self.key.mkdir(mode=0o700)
        with self.assertRaises(launcher.LaunchError):
            launcher.launch()
        for request in self.connection.request.call_args_list:
            self.assertEqual(request.kwargs["headers"], {})
        self.cli.assert_not_called()
        self.cmd.assert_not_called()
        self.browser.assert_not_called()

    def test_uses_default_unit_waits_for_boot_and_rereads_credential(self):
        self.key.unlink()

        def manager(args, **kwargs):
            if "show" in args:
                return result("loaded\n")
            self.key.write_text(self.token)
            self.key.chmod(0o600)
            return result()

        self.cmd.side_effect = manager
        self.connection.getresponse.side_effect = [
            ConnectionRefusedError(),
            TimeoutError(),
            ConnectionRefusedError(),
            reply(),
            reply(200, self.workspace),
        ]
        launcher.launch()
        self.assertEqual(self.cmd.call_count, 2)
        self.assertEqual(
            self.cmd.call_args.args[0], ["systemctl", "--user", "start", "jarvis.service"]
        )
        self.browser.assert_called_once()
        self.cli.assert_not_called()

    def test_boot_deadline_never_falls_back_to_second_server(self):
        self.cmd.side_effect = [result("loaded"), result()]
        self.connection.request.side_effect = ConnectionRefusedError()
        with patch.object(launcher.time, "monotonic", side_effect=[0, 0, 30]):
            with self.assertRaisesRegex(launcher.LaunchError, "still starting"):
                launcher.launch()
        self.assertEqual(self.cmd.call_count, 2)
        self.browser.assert_not_called()
        self.cli.assert_not_called()

    def test_existing_or_authenticated_timeout_never_starts_a_server(self):
        for responses in ([TimeoutError()], [reply(), TimeoutError()]):
            self.connection.getresponse.side_effect = responses
            with self.assertRaises(TimeoutError):
                launcher.launch()
        self.cmd.assert_not_called()
        self.browser.assert_not_called()
        self.cli.assert_not_called()

    def test_service_manager_failures_never_start_cli(self):
        self.connection.request.side_effect = ConnectionRefusedError()
        for responses in (
            [result("masked")],
            [result("loaded"), result(code=1)],
            [subprocess.TimeoutExpired("systemctl", 4)],
            [result("loaded"), subprocess.TimeoutExpired("systemctl", 8)],
        ):
            self.cmd.side_effect = responses
            with self.assertRaises((launcher.LaunchError, subprocess.TimeoutExpired)):
                launcher.launch()
        self.cli.assert_not_called()
        self.browser.assert_not_called()

    def test_unmanaged_fallback_handles_missing_systemd_and_custom_home(self):
        self.connection.request.side_effect = ConnectionRefusedError()
        for response in (
            FileNotFoundError(),
            result("not-found\n"),
            result("", 1, "Failed to connect to bus"),
            result("", 1, "Failed to connect to user scope bus via local transport"),
        ):
            self.cmd.side_effect = [response]
            launcher.launch()
        os.environ["JARVIS_HOME"] = str(self.root / "custom")
        self.cmd.reset_mock()
        launcher.launch()
        self.cmd.assert_not_called()
        self.assertEqual(self.cli.call_args_list, [call(["serve", "--open"])] * 5)
        self.browser.assert_not_called()

    def test_second_unmanaged_click_cannot_start_duplicate(self):
        self.connection.request.side_effect = ConnectionRefusedError()
        self.cmd.return_value = result("not-found")

        def second_click(_args):
            with self.assertRaisesRegex(launcher.LaunchError, "already starting"):
                launcher.launch()

        self.cli.side_effect = second_click
        launcher.launch()
        self.cli.assert_called_once()

    def test_gui_falls_back_to_notification_without_private_details(self):
        self.connection.getresponse.side_effect = [reply(), reply(200, self.workspace)]
        self.browser.side_effect = OSError(self.token)
        self.cmd.side_effect = [FileNotFoundError(), result()]
        with redirect_stderr(io.StringIO()) as stream:
            self.assertEqual(launcher.desktop(), 1)
        self.assertEqual([c.args[0][0] for c in self.cmd.call_args_list], ["zenity", "notify-send"])
        self.assertNotIn(self.token, str(self.cmd.call_args_list) + stream.getvalue())
        self.cli.assert_not_called()

    def test_launcher_mark_matches_the_dashboard(self):
        assets = ROOT / "src/jarvis/static"
        svg = ElementTree.parse(assets / "jarvis.svg")
        path = svg.find("{http://www.w3.org/2000/svg}path")
        self.assertIn("logo:'" + path.get("d") + "'", (assets / "dashboard.js").read_text())
