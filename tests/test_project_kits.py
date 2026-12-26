import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jarvis import build_shelf, desktop_hub, project_kits
from jarvis.workspace import Workspace


class ProjectKits(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.host = self.base / "kits"
        self.enterContext(patch.object(project_kits, "_root", return_value=self.host))
        self.star = self.host / "starters"
        for kind, (_, names) in project_kits._TEMPLATES.items():
            folder = self.star / kind
            folder.mkdir(0o700, parents=True)
            for name in names:
                file = folder / name
                file.write_bytes(b"sample source")
                file.chmod(0o600)
        self.binary = self.host / "blender-5.2.6/blender"
        self.binary.parent.mkdir(mode=0o700)
        self.binary.write_bytes(b"not an executable")
        self.binary.chmod(0o700)
        for p in (self.host, self.star):
            p.chmod(0o700)
        self.root = self.base / "workspace"
        self.root.mkdir()
        self.files = Workspace(self.root)
        self.stub = Mock(agent_client=False)
        app = self.stub.server.app
        app.agent.tools.policy = "ask"
        app.agent.tools.files = self.files
        app.agent.settings = SimpleNamespace(inbox=self.base / "inbox", home=self.base / "home")
        self.settings = app.agent.settings

    def action(self, op, **fields):
        self.stub.path = "/api/desktop/" + op
        self.stub._body.return_value = fields
        self.assertTrue(desktop_hub.route(self.stub, "POST", self.stub.path))
        return self.stub._json.call_args.args[0]

    def test_fresh_private_copies_have_visible_source(self):
        self.assertEqual(self.action("kits"), dict(mod=True, scene=True, blender=True))
        for kind in ("mod", "scene"):
            first = self.action("kit", kind=kind)
            second = self.action("kit", kind=kind)
            self.assertNotEqual(first, second)
            for data in (first, second):
                target = self.root / data["folder"]
                entry = self.root / data["entry"]
                self.assertEqual(entry.parent, target)
                self.assertTrue(build_shelf._language(entry.name))
                self.assertEqual(target.stat().st_mode & 0o777, 0o700)
                for src in (self.star / kind).iterdir():
                    copy = target / src.name
                    self.assertEqual(copy.read_bytes(), src.read_bytes())
                    self.assertFalse(copy.samefile(src))
                    self.assertEqual(copy.stat().st_mode & 0o777, 0o600)

    def test_conflicts_never_overwrite(self):
        with patch.object(project_kits.secrets, "token_hex", return_value="deadbeef"):
            original = self.action("kit", kind="scene")
            path = self.root / original["entry"]
            path.write_text("my changes")
            with self.assertRaises(ValueError):
                self.action("kit", kind="scene")
            self.assertEqual(path.read_text(), "my changes")
            self.assertEqual(list(self.root.iterdir()), [path.parent])

    def test_failed_write_does_not_leave_a_partial_project(self):
        visits = []

        def fail_on_second_file(fd):
            visits.append(fd)
            if len(visits) == 2:
                (stage,) = self.root.iterdir()
                self.assertTrue(stage.name.startswith("."))
                self.assertEqual(len(list(stage.iterdir())), 2)
                raise OSError("synthetic full disk")

        with patch.object(project_kits.os, "fsync", side_effect=fail_on_second_file):
            with self.assertRaises(ValueError):
                self.action("kit", kind="mod")
        self.assertEqual(len(visits), 2)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_directory_created_during_publish_is_not_replaced_even_if_empty(self):
        rename = project_kits.no_replace
        competitor = []

        def race(src, stage, dst, folder):
            self.assertEqual(
                {p.name for p in (self.root / stage).iterdir()},
                set(project_kits._TEMPLATES["scene"][1]),
            )
            destination = self.root / folder
            destination.mkdir()
            competitor.append(destination)
            rename(src, stage, dst, folder)

        with patch.object(project_kits, "no_replace", side_effect=race):
            with self.assertRaises(ValueError):
                self.action("kit", kind="scene")
        self.assertEqual(list(self.root.iterdir()), competitor)
        self.assertEqual(list(competitor[0].iterdir()), [])

    def test_short_write_is_not_published(self):
        with patch.object(project_kits.os, "write", return_value=3):
            with self.assertRaisesRegex(ValueError, "Incomplete starter"):
                self.action("kit", kind="scene")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_cleanup_preserves_replacements_and_unrelated_entries(self):
        def race(src, stage, dst, folder):
            directory = self.root / stage
            overwritten = directory / "HelloMod.java"
            overwritten.unlink()
            overwritten.write_text("replacement")
            (directory / "README.md").write_text("edited elsewhere")
            (directory / "unrelated").write_text("unrelated")
            raise FileExistsError("synthetic conflict")

        with patch.object(project_kits, "no_replace", side_effect=race):
            with self.assertRaises(ValueError):
                self.action("kit", kind="mod")
        (stage,) = self.root.iterdir()
        self.assertTrue(stage.name.startswith("."))
        self.assertEqual(
            {p.name: p.read_text() for p in stage.iterdir()},
            {
                "HelloMod.java": "replacement",
                "README.md": "edited elsewhere",
                "unrelated": "unrelated",
            },
        )

    def test_post_publish_sync_failure_does_not_delete_the_project(self):
        rename = project_kits.no_replace

        def sync_error(*args):
            rename(*args)
            raise OSError("synthetic directory sync error")

        with patch.object(project_kits, "no_replace", side_effect=sync_error):
            with self.assertRaisesRegex(ValueError, "Check My builds"):
                self.action("kit", kind="scene")
        (folder,) = self.root.iterdir()
        self.assertTrue(folder.name.startswith("Dusk-Grove-"))
        self.assertEqual(
            {p.name for p in folder.iterdir()}, set(project_kits._TEMPLATES["scene"][1])
        )

    def test_scene_export_owner_only_and_exact_fields(self):
        fields = dict(folder="Dusk-Grove-0123abcd", source="mesh", preset="glb")
        with patch("jarvis.scene_export.export", return_value={"entry": "Test.glb"}) as run:
            self.assertEqual(self.action("scene-export", **fields), {"entry": "Test.glb"})
            self.stub._keys.assert_called_once_with(fields, set(fields), set(fields))
            self.stub.agent_client = True
            with self.assertRaises(PermissionError):
                self.action("scene-export", **fields)
            self.stub.agent_client = False
            with (
                patch.object(self.stub.server.app.agent.tools, "policy", "read-only"),
                self.assertRaises(PermissionError),
            ):
                self.action("scene-export", **fields)
            self.settings.inbox = self.base
            with self.assertRaises(PermissionError):
                self.action("scene-export", **fields)
            run.assert_called_once_with(
                self.files, fields["folder"], fields["source"], fields["preset"]
            )

    def test_no_arbitrary_paths_or_inbox_copies(self):
        for value in ("../../home", "", None, ["mod"], "MOD"):
            with self.assertRaises(ValueError):
                self.action("kit", kind=value)
        self.settings.inbox = self.base
        with self.assertRaises(PermissionError):
            self.action("kit", kind="mod")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_missing_changed_linked_or_oversize_template_aborts_before_copy(self):
        incoming = self.star / "mod/hello-fabric.jar"
        outside = self.base / "outside"
        incoming.rename(outside)
        for state in ("missing", "symlink", "hardlink", "untrusted", "large"):
            if state == "symlink":
                incoming.symlink_to(outside)
            elif state == "hardlink":
                os.link(outside, incoming)
            elif state == "untrusted":
                incoming.write_bytes(b"not trusted")
                incoming.chmod(0o666)
            elif state == "large":
                incoming.write_bytes(b"x" * (project_kits._LIMIT + 1))
                incoming.chmod(0o600)
            self.assertFalse(self.action("kits")["mod"])
            with self.assertRaises(ValueError):
                self.action("kit", kind="mod")
            self.assertEqual(list(self.root.iterdir()), [])
            incoming.unlink(missing_ok=True)

    def test_blender_uses_fixed_offline_arguments_and_no_user_path(self):
        with patch.object(project_kits.subprocess, "run") as call:
            self.assertEqual(self.action("blender"), {"ok": True})
            args = call.call_args.args[0]
            self.assertEqual(
                args[-4:],
                [str(self.binary), "--offline-mode", "--factory-startup", "--disable-autoexec"],
            )
            self.assertNotIn("shell", call.call_args.kwargs)
            self.binary.chmod(0o777)
            self.assertFalse(self.action("kits")["blender"])
            with self.assertRaises(ValueError):
                self.action("blender")
            call.assert_called_once()
