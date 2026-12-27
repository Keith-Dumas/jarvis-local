"""Disposable accounts and inert fixtures. No real user service, bus or network."""

import argparse
import contextlib
import hashlib
import importlib.util
import io
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis import desktop_hub

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("extras", ROOT / "scripts/setup_extras.py")
extras = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", sys.path.copy()):
    spec.loader.exec_module(extras)


def asset(path, text="fixture", executable=False):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o700 if executable else 0o600)
    return path


class ExtraTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.home / "cache"
        self.opts = argparse.Namespace(
            studio_folder=None, cache=self.cache, fetch=False, jdk=self.home / "jdk"
        )
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(
            patch.object(extras.urllib.request, "urlopen", side_effect=AssertionError("No network"))
        )
        self.system = self.enterContext(
            patch.object(extras.subprocess, "run", side_effect=AssertionError("No services"))
        )
        self.mask = os.umask(0o077)
        self.addCleanup(os.umask, self.mask)

    def go(self, action, component):
        self.opts.action = action
        self.opts.component = component
        extras.setup(self.home, self.opts)

    def prerequisites(self, name):
        if name == "studio":
            app = self.home / ".local/share/frame-studio"
            for file in ("server.py", "jobs.py", "engine.py", "ComfyUI/main.py", "venv/bin/python"):
                asset(app / file, executable=file == "venv/bin/python")
        else:
            app = self.home / "Desktop/model-chat"
            for file in (
                "manage.py",
                "relay/bridge.py",
                "relay/live_sessions.py",
                "relay/model.py",
            ):
                asset(app / file)
        return self.home / extras.TARGETS[name][0]

    def test_blank_account_diagnosis_is_read_only(self):
        for name in ("studio", "guest", "blender", "minecraft"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Missing"):
                self.go("doctor", name)
        self.assertFalse(list(self.home.iterdir()))

    def test_missing_service_sources_never_install_units(self):
        for name in ("studio", "guest"):
            with self.assertRaises(FileNotFoundError):
                self.go("install", name)
            self.assertFalse((self.home / extras.TARGETS[name][0]).exists())

    def test_optional_units_do_not_start_enable_or_copy_settings(self):
        for name in ("studio", "guest"):
            unit = self.prerequisites(name)
            self.go("install", name)
            text = unit.read_text()
            self.assertNotIn(str(self.home), text)
            self.assertNotIn("WantedBy", text)
            self.assertNotIn("password", text.lower())
            self.assertNotIn("workers.dev", text)
            self.assertIn("UMask=0077", text)
            self.go("doctor", name)
            self.go("upgrade", name)
            with patch.object(extras, "inactive") as idle:
                self.go("remove", name)
                idle.assert_called_once_with(unit.name)
            self.assertFalse(unit.exists())
        self.system.assert_not_called()

    def test_unit_has_to_be_idle_and_unmodified(self):
        unit = self.prerequisites("guest")
        self.go("install", "guest")
        with patch.object(extras, "inactive", side_effect=ValueError("active")):
            with self.assertRaisesRegex(ValueError, "active"):
                self.go("remove", "guest")
        unit.write_text("my custom settings")
        with self.assertRaisesRegex(ValueError, "Modified"):
            self.go("remove", "guest")
        self.assertEqual(unit.read_text(), "my custom settings")

    def test_preexisting_service_and_personal_data_stay_unmanaged(self):
        unit = self.prerequisites("studio")
        asset(unit, "custom service")
        paths = [
            self.home / "JarvisWorkspace/demo/PrivateMod.java",
            self.home / "JarvisInbox/file.txt",
            self.home / ".local/share/jarvis/jarvis.sqlite3",
        ]
        for path in paths:
            asset(path)
        self.go("upgrade", "studio")
        self.go("remove", "studio")
        self.assertEqual(unit.read_text(), "custom service")
        self.assertTrue(all(path.read_text() == "fixture" for path in paths))

    def test_folder_names_cannot_add_directives_or_escape(self):
        self.prerequisites("studio")
        for name in ("..", "foo\nOther=1", "%h", "../folder", ""):
            self.opts.studio_folder = name
            with self.assertRaises(ValueError):
                self.go("install", "studio")

    def test_symlink_or_unowned_target_is_not_touched(self):
        out = self.home / "elsewhere"
        out.mkdir()
        (self.home / ".config").symlink_to(out)
        with self.assertRaises(ValueError):
            self.go("install", "guest")
        self.assertFalse(list(out.iterdir()))

    def test_forged_receipt_cannot_name_an_unrelated_file(self):
        personal = asset(self.home / "important")
        asset(self.home / ".local/state/jarvis-extras/blender.json", '{"important":"abc"}')
        with self.assertRaisesRegex(ValueError, "Invalid installation receipt"):
            self.go("remove", "blender")
        self.assertTrue(personal.is_file())

    def test_checksum_and_size_gates_before_unpacking(self):
        asset(self.cache / extras.TAR, "bad archive")
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            self.go("install", "blender")
        self.assertFalse((self.home / extras.KITS).exists())
        with self.assertRaisesRegex(ValueError, "size"):
            extras.transfer(io.BytesIO(b"123"), self.home / "copy", "", 2)
        for name in extras._HASHES:
            self.assertTrue(extras.url(name).startswith("https://maven."))
        self.assertIn("68.0.1", extras.url("forge-libs/26.4.1-68.0.2.jar"))

    def test_explicit_network_intent_identity_and_error_guidance(self):
        self.opts.cache = None
        name = next(iter(extras._HASHES))
        target = self.home / "jar"
        with self.assertRaisesRegex(ValueError, "--cache"):
            extras.download(self.opts, name, target)
        self.opts.fetch = True
        fail = extras.urllib.error.HTTPError("https://example.org", 403, "Forbidden", {}, None)
        with patch.object(extras.urllib.request, "urlopen", side_effect=fail) as fetch:
            with self.assertRaisesRegex(ValueError, "HTTP 403.*--cache"):
                extras.download(self.opts, name, target)
            self.assertTrue(fail.closed)
            request = fetch.call_args.args[0]
            self.assertTrue(request.full_url.startswith("https://maven.minecraftforge.net/"))
            self.assertTrue(request.get_header("User-agent").startswith("JARVIS-Local"))
        self.assertFalse(target.exists())

    def test_install_3_1_partial_kit_then_remove_only_new_assets(self):
        old = asset(self.home / extras.KITS / extras.BLENDER / "blender", executable=True)

        def build(target, binary):
            self.assertEqual(binary, old)
            for name in ("Grove.obj", "Grove.blend", "README.md"):
                asset(target / name)

        with patch.object(extras.starter, "scene", side_effect=build) as scene:
            self.go("upgrade", "blender")
            self.go("upgrade", "blender")
            self.go("doctor", "blender")
            scene.assert_called_once()
        self.go("remove", "blender")
        self.assertTrue(old.exists())
        self.assertFalse((self.home / extras.KITS / "starters/scene").exists())

    @unittest.skipUnless(hasattr(tarfile, "data_filter"), "Python tarfile data filter required")
    def test_staged_installs_roll_back_on_destination_race(self):
        source = asset(self.home / "binary", executable=True)
        self.cache.mkdir()
        pkg = self.cache / extras.TAR
        with tarfile.open(pkg, "w:xz") as tar:
            tar.add(source, arcname=extras.TAR.removesuffix(".tar.xz") + "/blender")
        conflict = self.home / extras.KITS / "starters/scene"

        def build(target, binary):
            self.assertTrue(binary.exists())
            for name in ("Grove.obj", "Grove.blend", "README.md"):
                asset(target / name)
            asset(conflict / "user-edit.txt")

        with (
            patch.object(extras.starter, "scene", side_effect=build),
            patch.object(extras, "BLENDER_SHA", hashlib.sha256(pkg.read_bytes()).hexdigest()),
        ):
            with self.assertRaises(FileExistsError):
                self.go("install", "blender")
        self.assertFalse((self.home / extras.KITS / extras.BLENDER).exists())
        self.assertTrue((conflict / "user-edit.txt").exists())

    def test_wheel_desktop_helper_stays_in_checkout(self):
        prefix = self.home / ".venv"
        module = prefix / "lib/python3.14/site-packages/jarvis/desktop_hub.py"
        helper = asset(self.home / "scripts/ask_desktop.py")
        asset(self.home / "install.py")
        with (
            patch.object(desktop_hub, "__file__", str(module)),
            patch.object(sys, "prefix", str(prefix)),
        ):
            self.assertEqual(desktop_hub._desktop_script("ask"), helper)
            with self.assertRaises(KeyError):
                desktop_hub._desktop_script("../../other")
            with patch.object(sys, "prefix", str(self.home / "other/.venv")):
                with self.assertRaises(PermissionError):
                    desktop_hub._desktop_script("ask")
            helper.chmod(0o666)
            with self.assertRaises(PermissionError):
                desktop_hub._desktop_script("ask")
