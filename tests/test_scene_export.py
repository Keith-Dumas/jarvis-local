"""Private offline 3D export checks. Real Blender is opt-in and uses fresh copies."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis import build_shelf, project_kits, scene_export
from jarvis.workspace import Workspace


class SceneExport(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = base / "workspace"
        self.folder = "Dusk-Grove-0123abcd"
        self.scene = self.root / self.folder
        self.scene.mkdir(parents=True)
        self.files = Workspace(self.root)
        self.blend = self.scene / "Grove.blend"
        self.blend.write_bytes(b"snapshot")
        (self.scene / "Grove.obj").write_bytes(b"mesh")
        binary = base / "install" / "blender"
        binary.parent.mkdir()
        self.enterContext(patch.object(project_kits, "_blender", return_value=binary))
        self.proc = self.enterContext(patch.object(subprocess, "run", side_effect=self.renderer))

    def renderer(self, cmd, *, pass_fds, **kwargs):
        self.assertIn("--unshare-all", cmd)
        self.assertIn("--offline-mode", cmd)
        self.assertIn("--disable-autoexec", cmd)
        self.assertIn("--clearenv", cmd)
        self.assertNotIn(str(self.scene), str(cmd))
        self.assertEqual(cmd[-3], "--")
        self.assertLessEqual(kwargs["timeout"], 60)
        self.assertTrue(kwargs["check"])
        _, snap, out = pass_fds
        source, fmt = cmd[-2:]
        self.assertEqual(os.read(snap, 100), b"mesh" if source == "mesh" else b"snapshot")
        folder = Path(f"/proc/self/fd/{out}")
        (folder / "checked.json").write_text("[2,4]")
        (folder / ("Grove." + fmt)).write_bytes(b"o sample\n")

    def go(self):
        return project_kits.action(
            self.files, "scene-export", {"folder": self.folder, "preset": "obj", "source": "scene"}
        )

    def test_separate_immutable_copies_and_fixed_sandbox(self):
        first = self.go()
        self.assertEqual(first["objects"], 2)
        self.assertEqual(first["triangles"], 4)
        self.assertEqual((self.root / first["entry"]).read_bytes(), b"o sample\n")
        second = scene_export.export(self.files, self.folder, "mesh", "obj")
        self.assertNotEqual(first["entry"], second["entry"])
        self.assertEqual(self.blend.read_bytes(), b"snapshot")
        self.assertEqual(self.proc.call_count, 2)

    def test_reject_injected_fields_and_missing_source(self):
        for folder, source, fmt in [
            ("../" + self.folder, "scene", "obj"),
            (self.folder, "scene", "glb --x"),
            (self.folder, ["scene"], "glb"),
            (self.folder, "mesh/../../x", "stl"),
            (self.folder, "scene", None),
        ]:
            with self.assertRaises(ValueError):
                scene_export.export(self.files, folder, source, fmt)
        self.blend.unlink()
        with self.assertRaises(ValueError):
            self.go()
        self.proc.assert_not_called()

    def test_refuse_links_and_oversize_before_export(self):
        other = self.root / "outside"
        self.blend.rename(other)
        self.blend.symlink_to(other)
        with self.assertRaises(ValueError):
            self.go()
        self.blend.unlink()
        os.link(other, self.blend)
        with self.assertRaises(ValueError):
            self.go()
        self.blend.unlink()
        with self.blend.open("wb") as f:
            f.truncate(scene_export._LIMIT + 1)
        with self.assertRaises(ValueError):
            self.go()
        self.proc.assert_not_called()

    def test_no_publish_on_corruption_timeout_or_busy(self):
        for fmt in ("glb", "stl"):
            with self.assertRaisesRegex(ValueError, "could not verify"):
                scene_export.export(self.files, self.folder, "mesh", fmt)
        with scene_export._GATE, self.assertRaisesRegex(ValueError, "Another scene"):
            self.go()
        self.proc.side_effect = subprocess.TimeoutExpired("blender", 1)
        with self.assertRaisesRegex(ValueError, "Export failed"):
            self.go()
        self.assertEqual(list(self.root.iterdir()), [self.scene])
        self.proc.side_effect = self.renderer
        self.go()

    def test_binary_outputs_indexed_for_reveal_only(self):
        for file in ("Grove.glb", "Grove.stl"):
            self.assertTrue(build_shelf._language(file))


@unittest.skipUnless(os.getenv("JARVIS_TEST_LOCAL_BLENDER") == "1", "Needs a local Blender kit")
class InstalledBlender(unittest.TestCase):
    def test_round_trip_all_sources_and_presets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = Workspace(root)
            scene = project_kits.action(files, "kit", {"kind": "scene"})
            pristine = {f.name: f.read_bytes() for f in (root / scene["folder"]).iterdir()}
            outputs = set()
            for source in ("scene", "mesh"):
                for preset in ("glb", "obj", "stl"):
                    with self.subTest(source=source, preset=preset):
                        result = scene_export.export(files, scene["folder"], source, preset)
                        target = root / result["entry"]
                        self.assertEqual(target.stat().st_size, result["size"])
                        self.assertEqual(target.suffix, "." + preset)
                        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
                        self.assertGreater(result["objects"], 0)
                        self.assertGreater(result["triangles"], 0)
                        outputs.add(target.parent)
            self.assertEqual(len(outputs), 6)
            self.assertEqual(
                {f.name: f.read_bytes() for f in (root / scene["folder"]).iterdir()}, pristine
            )
