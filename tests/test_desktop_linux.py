import base64
import builtins
import json
import os
import runpy
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(_ROOT / d) for d in ("scripts", "src")]

_old_umask = os.umask(0o077)
try:
    import desktop_linux as gui
    import pair_desktop
finally:
    os.umask(_old_umask)


class TestLoadSavePrefs(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._cfg = Path(self._tmp.name) / "desktop.json"
        self._patch = mock.patch.object(gui, "_CFG", self._cfg)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self._tmp.cleanup()

    def test_load_prefs_missing_file(self):
        self.assertIsNone(gui._load_prefs())

    def test_save_and_load_roundtrip(self):
        gui._save_prefs(True, False)
        self.assertTrue(self._cfg.exists())
        self.assertEqual(stat.S_IMODE(self._cfg.stat().st_mode), 0o600)
        self.assertEqual(gui._load_prefs(), {"autostart": True, "inbox": False})

    def test_load_prefs_rejects_non_dict(self):
        self._cfg.write_text("[1, 2, 3]")
        self.assertIsNone(gui._load_prefs())

    def test_load_prefs_rejects_non_bool_autostart(self):
        self._cfg.write_text(json.dumps({"autostart": "yes", "inbox": True}))
        self.assertIsNone(gui._load_prefs())

    def test_load_prefs_rejects_non_bool_inbox(self):
        self._cfg.write_text(json.dumps({"autostart": True, "inbox": 1}))
        self.assertIsNone(gui._load_prefs())

    def test_load_prefs_rejects_missing_keys(self):
        self._cfg.write_text(json.dumps({"autostart": True}))
        self.assertIsNone(gui._load_prefs())

    def test_load_prefs_rejects_invalid_json(self):
        self._cfg.write_text("{not json")
        self.assertIsNone(gui._load_prefs())


class TestSettingsDialog(unittest.TestCase):
    def test_defaults_false_false(self):
        with mock.patch.object(gui, "_zenity", return_value=None) as mz:
            self.assertIsNone(gui._settings_dialog(False, False))
        args = mz.call_args[0]
        self.assertIn("FALSE", args)
        self.assertNotIn("TRUE", args)

    def test_cancellation_returns_none(self):
        with mock.patch.object(gui, "_zenity", return_value=None):
            self.assertIsNone(gui._settings_dialog(False, False))

    def test_accepting_checklist(self):
        with mock.patch.object(gui, "_zenity", return_value="|".join(gui._LABELS)):
            result = gui._settings_dialog(False, False)
        self.assertEqual(result, (True, True))

    def test_partial_selection(self):
        with mock.patch.object(gui, "_zenity", return_value=gui._LABELS[0]):
            result = gui._settings_dialog(False, False)
        self.assertEqual(result, (True, False))


class TestPairDesktopReadInvite(unittest.TestCase):
    def _make_zip(self, tmp, members, invite=None):
        path = Path(tmp) / "invite.zip"
        with zipfile.ZipFile(path, "w") as zf:
            for name, data in members.items():
                zf.writestr(name, data)
            if invite is not None:
                zf.writestr("invite.json", json.dumps(invite))
        return path

    def test_valid_kind_ai(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._make_zip(tmp, {}, {"kind": "ai"})
            kind, raw_bytes = pair_desktop.read_invite(path)
            self.assertEqual(kind, "ai")
            self.assertEqual(json.loads(raw_bytes), {"kind": "ai"})

    def test_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invite.zip"
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr("../etc/passwd", "x")
                zf.writestr("invite.json", json.dumps({"kind": "ai"}))
            with self.assertRaises(ValueError) as ctx:
                pair_desktop.read_invite(path)
            self.assertIn("Traversal", str(ctx.exception))

    def test_rejects_absolute_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invite.zip"
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr("/etc/passwd", "x")
                zf.writestr("invite.json", json.dumps({"kind": "ai"}))
            with self.assertRaises(ValueError):
                pair_desktop.read_invite(path)

    def test_rejects_missing_invite_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invite.zip"
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr("readme.txt", "hello")
            with self.assertRaises(ValueError) as ctx:
                pair_desktop.read_invite(path)
            self.assertIn("invite.json", str(ctx.exception))

    def test_ambiguous_role_never_reaches_the_installer(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._make_zip(tmp, {"invite.json": '{"kind":"compute","kind":"ai"}'})
            with self.assertRaisesRegex(ValueError, "unique fields"):
                pair_desktop.read_invite(path)


class TestPairDesktopDialogs(unittest.TestCase):
    def test_private_cleanup_preserves_unrelated_and_replaced_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "helper"
            folder.mkdir(mode=0o700)
            with pair_desktop.prepare("compute", b"{}", folder):
                (folder / "mine").write_bytes(b"personal")
                replacement = folder / "worker.py"
                replacement.unlink()
                replacement.write_bytes(b"updated")
            self.assertEqual({p.name for p in folder.iterdir()}, {"mine", "worker.py"})
            self.assertEqual(replacement.read_bytes(), b"updated")

    def test_ssh_check_is_local_and_handles_socket_activation(self):
        with (
            mock.patch.object(Path, "is_file", return_value=False) as present,
            mock.patch.object(subprocess, "run") as command,
        ):
            self.assertIn("openssh-server", pair_desktop._ssh_problem())
            command.assert_not_called()
            present.return_value = True
            command.return_value = SimpleNamespace(returncode=0, stdout="")
            self.assertIn("port 22", pair_desktop._ssh_problem())
            self.assertEqual(
                command.call_args.args[0], ["/usr/bin/ss", "-H", "-ltn", "sport = :22"]
            )
            command.return_value.stdout = "LISTEN 0 4096 *:22 *:*\n"
            self.assertIsNone(pair_desktop._ssh_problem())

    def test_ai_sources_open_file_pickers_and_still_require_the_publisher_digest(self):
        helper = runpy.run_path(str(_ROOT / "deploy/quick_ai.py"))
        with tempfile.TemporaryDirectory() as folder:
            exe, model = Path(folder) / "llama-server", Path(folder) / "demo model.gguf"
            exe.write_bytes(b"\x7fELFdummy")
            exe.chmod(0o700)
            model.write_bytes(b"GGUFdummy")
            with (
                mock.patch.object(
                    pair_desktop, "zen", side_effect=[str(exe), str(model), "a" * 64]
                ) as dialog,
                mock.patch.object(
                    builtins, "input", side_effect=lambda prompt: pair_desktop._prompt(prompt, "")
                ),
                mock.patch("builtins.print"),
            ):
                self.assertEqual(helper["_inputs"]("cpu")["models/nine.gguf"], (model, "a" * 64))
            self.assertEqual(
                [call.args[0] for call in dialog.call_args_list],
                ["--file-selection", "--file-selection", "--entry"],
            )
            self.assertIn("SHA-256", " ".join(dialog.call_args.args))

    def test_preflight_warnings_survive_failure_and_cancel_never_starts_install(self):
        def failure(script, run_name):
            print("More free memory required")
            raise SystemExit("Resolve preflight warnings.")

        def approval(script, run_name):
            input("Type INSTALL to start this model")
            self.fail("Unexpected approval")

        previous = sys.argv, builtins.input
        with (
            mock.patch.object(runpy, "run_path", side_effect=failure) as runner,
            mock.patch.object(pair_desktop, "zen") as dialog,
            mock.patch.object(pair_desktop, "_install_progress") as progress,
        ):
            pair_desktop.run(Path("dummy"), "ai", False)
            self.assertIn("More free memory required", " ".join(dialog.call_args.args))
            runner.side_effect = approval
            dialog.return_value = "ALLOW"
            pair_desktop.run(Path("dummy"), "ai", False)
            progress.assert_not_called()
        self.assertEqual((sys.argv, builtins.input), previous)


@unittest.skipIf(os.getuid() == 0, "Desktop pairing runs as an ordinary account")
class TestPairDesktopEndToEnd(unittest.TestCase):
    """Use real packaged helpers and a disposable home. No SSH service or network involved."""

    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, HOME=str(self.home)))
        account = SimpleNamespace(pw_dir=str(self.home), pw_name="pilot")
        self.enterContext(mock.patch("pwd.getpwuid", return_value=account))
        self.assertEqual(Path.home(), self.home)
        self.command = self.enterContext(
            mock.patch.object(subprocess, "run", side_effect=self.fake)
        )
        self.ready = self.enterContext(
            mock.patch.object(pair_desktop, "_ssh_problem", return_value=None)
        )
        self.dialog = self.enterContext(mock.patch.object(pair_desktop, "zen"))
        self.zip = self.home / "kit.zip"
        self.key = self.home / ".ssh/authorized_keys"
        self.key.parent.mkdir()
        self.key.write_bytes(b"keep this login\n")
        self.argv = self.enterContext(mock.patch.object(sys, "argv", ["pair_desktop.py"]))

    def fake(self, argv, **kwargs):
        if argv[0] == "/usr/sbin/ip":
            addresses = [
                dict(family="inet", scope="global", local=ip)
                for ip in ("192.168.20.11", "192.168.20.7")
            ]
            return SimpleNamespace(stdout=json.dumps([dict(addr_info=addresses)]))
        self.assertEqual(argv[0], "/usr/bin/xdg-open")
        self.assertTrue(argv[1].startswith(self.home.as_uri() + "/JARVIS-helper-"))

    @staticmethod
    def public_key(index):
        raw = pair_desktop.quick_pc._RFC_KEY + bytes([index]) * 32
        return "ssh-ed25519 " + base64.b64encode(raw).decode()

    def make_kit(self, role):
        expires = int(time.time()) + 3600
        invite = dict(
            v=1,
            kind=role,
            name="cedar",
            label="Cedar",
            client_key=self.public_key(1),
            nonce="a" * 64,
            expires=expires,
            accept_until=expires - 120,
        )
        if role == "docs":
            invite["hub_ip"] = "192.168.20.11"
        with zipfile.ZipFile(self.zip, "w") as z:
            z.writestr("invite.json", json.dumps(invite))
            z.writestr(pair_desktop.ENTRIES[role], "raise RuntimeError('do not run ZIP code')")

    def test_cancel_at_prerequisite_never_seeds_a_directory(self):
        self.make_kit("compute")
        self.ready.return_value = "SSH unavailable"
        self.dialog.side_effect = [str(self.zip), "", None]
        pair_desktop.main()
        self.assertFalse(list(self.home.glob("JARVIS-helper-*")))
        self.assertEqual(self.key.read_bytes(), b"keep this login\n")
        self.command.assert_not_called()

    def test_expired_kit_never_asks_owner_to_enable_ssh(self):
        self.make_kit("compute")
        self.dialog.side_effect = [str(self.zip), ""]
        with mock.patch.object(pair_desktop.time, "time", return_value=time.time() + 7200):
            pair_desktop.main()
        self.assertIn("expired", " ".join(self.dialog.call_args.args))
        self.ready.assert_not_called()
        self.command.assert_not_called()
        self.assertFalse(list(self.home.glob("JARVIS-helper-*")))

    def test_ai_recovery_requires_exact_grant_and_private_unmodified_receipt(self):
        self.make_kit("ai")
        raw = pair_desktop.read_invite(self.zip)[1]
        invite = json.loads(raw)
        folder = self.home / "JARVIS-helper-ai"
        folder.mkdir(mode=0o700)
        grant = self.home / ".local/share/jarvis-agent/quick-ai.json"
        grant.parent.mkdir(parents=True)
        grant.write_bytes(raw)
        receipt = {k: invite[k] for k in ("v", "name", "kind", "nonce")}
        receipt.update(target="pilot@192.168.20.7", host_key=self.public_key(2), token="0" * 64)
        file = folder / "jarvis-pair.json"
        file.write_text(json.dumps(receipt))
        identity = mock.Mock(return_value=(receipt["target"], receipt["host_key"]))
        with mock.patch.object(runpy, "run_path", return_value={"local_identity": identity}):
            self.assertEqual(pair_desktop._resume(folder, raw, "ai"), receipt)
            file.chmod(0o644)
            with self.assertRaises(ValueError):
                pair_desktop._resume(folder, raw, "ai")
            file.chmod(0o600)
            file.write_text(json.dumps(receipt | {"token": "d" * 64}))
            with self.assertRaises(ValueError):
                pair_desktop._resume(folder, raw, "ai")
            file.write_text(json.dumps(receipt))
            grant.write_text(json.dumps(invite | {"name": "changed"}))
            with self.assertRaises(ValueError):
                pair_desktop._resume(folder, raw, "ai")
            identity.assert_called_once_with("192.168.20.7")

    def round_trip(self, role):
        self.make_kit(role)
        old_stat, old_text = Path.lstat, Path.read_text

        def virtual_stat(path):
            if path == pair_desktop._HOST_KEY:
                return SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_size=100, st_uid=0)
            return old_stat(path)

        def virtual_text(path, *args, **kwargs):
            if path == pair_desktop._HOST_KEY:
                return self.public_key(2)
            return old_text(path, *args, **kwargs)

        self.ready.side_effect = ["SSH unavailable", None]
        self.dialog.side_effect = [str(self.zip), "", "", "2", "ALLOW", "", ""]
        with (
            mock.patch.object(Path, "lstat", virtual_stat),
            mock.patch.object(Path, "read_text", virtual_text),
        ):
            pair_desktop.main()
        (folder,) = self.home.glob("JARVIS-helper-*")
        self.assertEqual([p.name for p in folder.iterdir()], ["jarvis-pair.json"])
        info = json.loads((folder / "jarvis-pair.json").read_bytes())
        self.assertEqual(info["target"], "pilot@192.168.20.7")
        self.assertEqual(info["kind"], role)
        self.assertIn("--list", self.dialog.call_args_list[3].args)
        shown = " ".join(self.dialog.call_args.args)
        self.assertIn(pair_desktop.quick_pc.fingerprint(self.public_key(2)), shown)
        self.assertNotIn(info["token"], repr(self.dialog.call_args_list))
        self.assertIn(b"restrict,", self.key.read_bytes())
        # Interrupted after installation. Reopen the exact kit without reinstalling,
        # then simulate a changed server key. Both paths must preserve SSH permissions.
        before = self.key.read_bytes()
        self.ready.side_effect = None
        with (
            mock.patch.object(Path, "lstat", virtual_stat),
            mock.patch.object(Path, "read_text", virtual_text),
            mock.patch.object(pair_desktop, "prepare", side_effect=AssertionError),
        ):
            self.dialog.side_effect = [str(self.zip), "", None]
            pair_desktop.main()
            self.assertIn("--ok-label=Open folder", self.dialog.call_args.args)
            changed = self.public_key(3)
            with mock.patch.object(self, "public_key", return_value=changed):
                self.dialog.side_effect = [str(self.zip), "", None]
                pair_desktop.main()
                self.assertIn("--error", self.dialog.call_args.args)
        self.assertEqual(self.key.read_bytes(), before)
        self.assertNotIn(info["token"], repr(self.dialog.call_args_list))
        self.argv.append("--remove")
        self.dialog.side_effect = [str(self.zip), "", "REMOVE", ""]
        pair_desktop.main()
        self.assertEqual(self.key.read_bytes(), b"keep this login\n")
        self.assertEqual(list(self.home.glob("JARVIS-helper-*")), [folder])
        self.assertEqual(self.ready.call_count, 4)
        self.argv.pop()
        self.dialog.side_effect = [str(self.zip), "", None]
        pair_desktop.main()
        self.assertIn("--error", self.dialog.call_args.args)

    def test_compute_setup_and_removal_offline(self):
        self.round_trip("compute")

    def test_documents_setup_and_removal_offline(self):
        self.round_trip("docs")


class TestControlAlreadyRunning(unittest.TestCase):
    def test_calls_verify_and_open_only(self):
        fake_settings = mock.MagicMock()
        with (
            mock.patch.object(gui.os, "getuid", return_value=1000),
            mock.patch.object(gui, "Settings") as MockSettings,
            mock.patch.object(gui, "status", return_value={"version": "1.0"}),
            mock.patch.object(gui, "_verify_and_open") as mock_verify,
            mock.patch.object(gui, "_systemctl") as mock_systemctl,
            mock.patch.object(gui, "_zenity") as mock_zenity,
            mock.patch.object(gui, "_load_prefs") as mock_load,
            mock.patch.object(gui, "_save_prefs") as mock_save,
            mock.patch.object(gui, "_start_service") as mock_start,
            mock.patch.object(gui, "read_token", return_value="tok"),
            mock.patch.object(gui, "wait_for_service"),
        ):
            MockSettings.from_env.return_value = fake_settings
            result = gui._control()

        self.assertEqual(result, 0)
        mock_verify.assert_called_once_with(fake_settings)
        mock_systemctl.assert_not_called()
        mock_zenity.assert_not_called()
        mock_load.assert_not_called()
        mock_save.assert_not_called()
        mock_start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
