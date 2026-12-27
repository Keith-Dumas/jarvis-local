"""Owner HTTP routes exercised in a disposable workspace, with no real Java or downloads."""

import http.client
import json
import os
import socket
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import test_release
from test_mod_inspect import FABRIC, JSON, PACK, archive

from jarvis.mod_inspect import MAX_ARCHIVE_BYTES

BASE = "/api/desktop/mod-"
CLASS = "local/river_tools/PrivateMod.class"
BUILD = {
    "loader": "forge",
    "minecraft": "1.20.1",
    "name": "River Tools",
    "mod_id": "river_tools",
    "dependency": "",
    "recipes": [{"inputs": ["minecraft:gravel"], "output": "minecraft:flint", "count": 1}],
    "folder": "",
}


class ModRoutes(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=home))
        for name in (
            "BackgroundJobs",
            "protection.Protection",
            "learning_web.LearningJobs",
            "InboxWatcher",
        ):
            self.enterContext(patch(f"jarvis.web.{name}.start"))
        fixture = test_release.WebTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        self.app, self.workspace = fixture.app, fixture.workspace
        self.port = fixture.server.server_port
        self.compile = self.enterContext(
            patch("jarvis.mod_compile.compile_source", return_value={CLASS: b"fake"})
        )

    def send(self, action, body, code=200, headers=None, method="POST"):
        binary = isinstance(body, bytes)
        content = body if binary else json.dumps(body).encode()
        headers = {
            "Authorization": "Bearer " + self.app.token,
            "Content-Type": "application/octet-stream" if binary else "application/json",
            **(headers or {}),
        }
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request(method, BASE + action, body=content, headers=headers)
            # The oversized header must be rejected before a body is read.
            # Half-close only the deliberately truncated, in-range upload.
            if "Content-Length" in headers and int(headers["Content-Length"]) <= MAX_ARCHIVE_BYTES:
                conn.sock.shutdown(socket.SHUT_WR)
            response = conn.getresponse()
            raw = response.read()
            self.assertIn(response.status, (code,) if isinstance(code, int) else code, raw[:300])
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
        for secret in (self.app.token, self.app.agent_token):
            self.assertNotIn(secret.encode(), raw)
        data = json.loads(raw)
        if response.status != 200:
            self.assertEqual(set(data), {"error"})
        return data

    def test_all_controls_are_browser_owner_only(self):
        for action, body in (
            ("profiles", {}),
            ("inspect", archive({JSON: FABRIC}).getvalue()),
            ("build", BUILD),
            ("read", {"folder": "Mod-river_tools-deadbeef"}),
        ):
            with self.subTest(action=action):
                for headers in (
                    {"Authorization": ""},
                    {"Authorization": "Bearer " + self.app.agent_token},
                    {"Origin": "https://wrong.example.invalid"},
                    {"Sec-Fetch-Site": "cross-site"},
                ):
                    self.send(action, body, 403, headers)
                self.send(action, body, 403, method="GET")
                self.send(action + "?path=private", body, 403)
                with patch.object(self.app.agent.tools, "policy", "read-only"):
                    self.send(action, body, 403)
        self.compile.assert_not_called()
        self.assertEqual(list(self.workspace.iterdir()), [])

    def test_inspect_uses_only_supplied_archive_and_writes_nothing(self):
        mod = archive({JSON: FABRIC, "Untrusted.class": b"ignored"}).getvalue()
        pack = archive({"manifest.json": PACK}).getvalue()
        self.assertEqual(self.send("inspect", mod)["mods"][0]["id"], "demo-mod")
        self.assertEqual(self.send("inspect", pack)["count"], 2)
        for body in (
            {"path": "private.jar"},
            b"",
            b"Not a jar",
            archive({"../bad": b"no", JSON: FABRIC}).getvalue(),
        ):
            self.send("inspect", body, 400)
        self.send("inspect", mod, 400, {"Content-Type": "text/plain"})
        self.send("inspect", mod, 400, {"Content-Encoding": "gzip"})
        self.send("inspect", b"", 400, {"Content-Length": str(MAX_ARCHIVE_BYTES + 1)})
        self.send("inspect", mod[:-2], 400, {"Content-Length": str(len(mod))})
        self.compile.assert_not_called()
        self.assertEqual(list(self.workspace.iterdir()), [])

    def test_profiles_and_requests_require_exact_fields(self):
        profiles = self.send("profiles", {})
        self.assertIn("1.20.1", profiles["forge"])
        self.assertTrue(profiles["fabric"])
        for action, body in (
            ("profiles", {"path": "other"}),
            ("build", dict(BUILD, command="not allowed")),
            ("build", dict(BUILD, source="never accept uploaded Java")),
            ("build", dict(BUILD, mod_id="../outside")),
            ("build", dict(BUILD, recipes=[{"output": "not a resource"}])),
            ("build", dict(BUILD, folder="../outside")),
            ("build", {}),
            ("read", {}),
            ("read", {"folder": "../outside"}),
            ("read", {"path": "other", "folder": "Mod-river_tools-deadbeef"}),
        ):
            with self.subTest(action=action, body=body):
                self.send(action, body, (400, 403))
        self.compile.assert_not_called()
        self.assertEqual(list(self.workspace.iterdir()), [])

    def artifact(self, result, key):
        relative = Path(result[key])
        self.assertFalse(relative.is_absolute())
        self.assertNotIn("..", relative.parts)
        self.assertEqual(relative.parts[0], result["folder"])
        path = self.workspace / relative
        self.assertTrue(path.is_file())
        self.assertFalse(path.is_symlink())
        return path

    def round_trip(self, body):
        built = self.send("build", body)
        folder = built["folder"]
        self.assertEqual(self.artifact(built, "entry").name, "PrivateMod.java")
        restored = self.send("read", {"folder": folder})
        self.assertEqual(restored, dict(body, folder=folder))
        jar = self.artifact(built, "jar")
        with zipfile.ZipFile(jar) as z:
            self.assertEqual(z.read(CLASS), b"fake")
        metadata = self.send("inspect", jar.read_bytes())
        self.assertEqual(metadata["loader"], body["loader"])
        self.assertIn(body["minecraft"], metadata["minecraft"])
        self.assertEqual(
            metadata["mods"], [dict(id="river_tools", name="River Tools", version="1.0.0")]
        )
        if not body["dependency"]:
            pack = self.artifact(built, "pack")
            profile = self.send("inspect", pack.read_bytes())
            self.assertEqual(profile["kind"], "modpack")
            self.assertEqual(profile["minecraft"], body["minecraft"])
            self.assertEqual(profile["loader"], body["loader"])
            self.assertEqual(profile["project"], body["name"])
            self.assertEqual(profile["count"], 0)
            self.assertEqual(profile["mods"], [])
            with zipfile.ZipFile(pack) as zipped:
                self.assertEqual(zipped.read("overrides/mods/" + jar.name), jar.read_bytes())
        return built

    def test_recipe_build_read_inspect_and_fresh_repeat_preserve_previous_source(self):
        first = self.round_trip(BUILD)
        source = self.artifact(first, "entry")
        source.write_text("// Existing edits")
        again = self.round_trip(BUILD)
        self.assertNotEqual(again["folder"], first["folder"])
        self.assertEqual(source.read_text(), "// Existing edits")
        self.assertEqual(self.compile.call_count, 2)

    def test_reveal_id_is_optional_and_checked_again_on_use(self):
        from jarvis import build_shelf

        with patch.object(build_shelf, "_portal_available", return_value=False):
            self.assertNotIn("reveal_id", self.send("build", BUILD))
        with patch.object(build_shelf, "_portal_available", return_value=True):
            result = self.send("build", BUILD)
        path = self.artifact(result, "entry")
        self.assertEqual(result["reveal_id"], build_shelf._key(result["entry"], path.stat()))
        path.write_text("// changed")
        with patch.object(build_shelf, "_show_folder") as reveal:
            with self.assertRaisesRegex(ValueError, "changed or moved"):
                build_shelf.reveal(self.app.agent, result["reveal_id"])
            reveal.assert_not_called()

    def test_fabric_rebuild_compiles_only_local_source_in_a_new_copy(self):
        settings = dict(BUILD, loader="fabric", minecraft="26.1")
        first = self.round_trip(settings)
        path = self.artifact(first, "entry")
        edited = path.read_text() + "\n// Local changes\n"
        path.write_text(edited)
        selected = dict(settings, folder=first["folder"])
        self.send("build", dict(selected, minecraft="1.20.1"), 400)
        self.send("build", dict(selected, mod_id="other"), 400)
        self.compile.assert_called_once()
        rebuilt = self.round_trip(dict(selected, recipes=[]))
        self.assertNotEqual(first["folder"], rebuilt["folder"])
        self.assertEqual(self.artifact(rebuilt, "entry").read_text(), edited)
        self.assertEqual(path.read_text(), edited)
        self.assertEqual(self.compile.call_args.args[2], edited)
        self.assertEqual(self.send("read", {"folder": first["folder"]}), selected)

    def test_failed_compile_never_publishes_an_incomplete_project(self):
        self.compile.side_effect = ValueError("Synthetic compiler unavailable")
        self.send("build", BUILD, 400)
        self.compile.side_effect = None
        self.compile.return_value = {"wrong/PrivateMod.class": b"fake"}
        self.send("build", BUILD, 400)
        self.assertEqual(list(self.workspace.iterdir()), [])

    def test_private_addon_and_code_only(self):
        addon = self.round_trip(dict(BUILD, dependency="tree_mod", recipes=[]))
        self.assertFalse(addon["pack"])
        with zipfile.ZipFile(self.artifact(addon, "jar")) as z:
            self.assertIn(b"tree_mod", z.read("META-INF/mods.toml"))
        self.compile.assert_called_once()

    def test_read_refuses_symlink_and_missing_project(self):
        result = self.round_trip(BUILD)
        alias = "Mod-river_tools-deadbeef"
        if alias == result["folder"]:
            alias = "Mod-river_tools-feedbeef"
        self.send("read", {"folder": alias}, (400, 403))
        (self.workspace / alias).symlink_to(
            self.workspace / result["folder"], target_is_directory=True
        )
        self.send("read", {"folder": alias}, (400, 403))
        self.compile.assert_called_once()
