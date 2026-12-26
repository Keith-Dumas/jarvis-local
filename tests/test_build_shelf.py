"""Browser-only workspace inventory, bounded source preview and folder picker."""

import hashlib
import json
import os
import subprocess
import unittest
from dataclasses import replace
from unittest.mock import patch

import test_release

from jarvis import build_shelf


class BuildShelf(test_release.Fixture):
    def list(self):
        return build_shelf.snapshot(self.agent)["builds"]

    def receipt(
        self, path, *, kind="compile", ok=True, status="complete", role="assistant", **extra
    ):
        metadata = {
            "build_checks": [
                dict(
                    path=str(path.relative_to(self.workspace)),
                    kind=kind,
                    success=ok,
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                )
            ],
            **extra,
        }
        chat = self.db.create_conversation("Shelf")
        turn = self.db.start_turn(chat, {}, [])
        self.db.add_message(chat, role, "Private chat", metadata, turn)
        self.db.finish_turn(turn, status)

    def test_discovers_games_and_scripts_without_opening_programs_or_inbox(self):
        self.settings.inbox.mkdir()
        (self.settings.inbox / "private.py").write_text("secret")
        (self.workspace / "Inbox").symlink_to(self.settings.inbox)
        (self.workspace / "link.rs").symlink_to(self.settings.inbox / "private.py")
        (self.workspace / "game").mkdir()
        (self.workspace / "game/main.rs").write_text("PRIVATE")
        binary = self.workspace / "game/game"
        binary.write_text("do not execute")
        binary.chmod(0o700)
        (self.workspace / "Swallow.HTML").write_text("PRIVATE")
        (self.workspace / "sort.py").write_text("PRIVATE")
        (self.workspace / "private-copy.py").hardlink_to(self.settings.inbox / "private.py")
        (self.workspace / ".hidden.py").touch()
        (self.workspace / "fake\u202e.py").touch()
        (self.workspace / "other.py").mkdir()
        os.mkfifo(self.workspace / "pipe.py")
        (self.workspace / "node_modules").mkdir()
        (self.workspace / "node_modules/private.py").touch()
        with patch("jarvis.build_shelf.subprocess.run") as run:
            items = {b["name"]: b for b in self.list()}
        run.assert_not_called()
        self.assertEqual(set(items), {"game", "Swallow", "sort"})
        self.assertEqual(items["game"]["binary"], "game")
        self.assertEqual(items["game"]["entry"], "game/main.rs")
        self.assertIsNone(items["game"]["check"])
        self.assertEqual(items["Swallow"]["language"], "HTML")
        self.assertNotIn("PRIVATE", json.dumps(items))

    def test_godot_uses_only_the_exact_project_marker_and_folder_name(self):
        game = self.workspace / "Games" / "Copper Cliffs"
        game.mkdir(parents=True)
        project = game / "project.godot"
        project.write_text('[application]\nconfig/name="PRIVATE"')
        self.receipt(project, kind="test")
        for name in ("scene.tscn", "main.gd", "backup.godot", "project.GODOT", "project.godot~"):
            (game / name).touch()
        (game / ".godot").mkdir()
        (game / ".godot/project.godot").touch()
        (self.workspace / "project.godot").touch()
        with (
            patch("jarvis.build_shelf._verified_check", side_effect=AssertionError("read marker")),
            patch("jarvis.build_shelf.subprocess.run") as run,
        ):
            items = {item["entry"]: item for item in self.list()}
        run.assert_not_called()
        key = "Games/Copper Cliffs/project.godot"
        self.assertEqual(set(items), {key, "project.godot"})
        self.assertEqual(items[key]["name"], "Copper Cliffs")
        self.assertEqual(items["project.godot"]["name"], self.workspace.name)
        self.assertEqual(items[key]["language"], "Godot")
        self.assertIsNone(items[key]["binary"])
        self.assertIsNone(items[key]["check"])
        self.assertNotIn("PRIVATE", json.dumps(items))

    def test_godot_rejects_special_files_links_and_replaced_project(self):
        self.settings.inbox.mkdir()
        private = self.settings.inbox / "project.godot"
        private.touch()
        (self.workspace / "Inbox").symlink_to(self.settings.inbox)
        for name in ("Fifo", "Directory", "Hardlink"):
            (self.workspace / name).mkdir()
        os.mkfifo(self.workspace / "Fifo/project.godot")
        (self.workspace / "Directory/project.godot").mkdir()
        (self.workspace / "Hardlink/project.godot").hardlink_to(private)
        self.assertEqual(self.list(), [])
        project = self.workspace / "project.godot"
        project.touch()
        key = self.list()[0]["id"]
        project.unlink()
        project.symlink_to(private)
        self.assertEqual(self.list(), [])
        with patch("jarvis.build_shelf._show_folder") as show:
            with self.assertRaisesRegex(ValueError, "Refresh"):
                build_shelf.reveal(self.agent, key)
            show.assert_not_called()

    def test_protects_inbox_even_if_it_is_a_real_workspace_folder(self):
        inbox = self.workspace / "inbox"
        inbox.mkdir()
        (inbox / "private.py").touch()
        (inbox / "project.godot").touch()
        self.agent.settings = replace(self.settings, import_inbox=inbox)
        self.assertEqual(self.list(), [])
        self.agent.settings = replace(self.settings, import_inbox=self.workspace)
        with self.assertRaises(PermissionError):
            self.list()

    def test_additional_program_sources_are_visible_without_new_exec_permissions(self):
        for item in ("service.ts", "dashboard.jsx", "page.css", "report.go", "demo.cpp"):
            (self.workspace / item).write_text("source")
        (self.workspace / "credentials.json").write_text("{}")
        entries = {i["entry"]: i["language"] for i in self.list()}
        self.assertEqual(
            entries,
            {
                "service.ts": "TypeScript",
                "dashboard.jsx": "JavaScript",
                "page.css": "CSS",
                "report.go": "Go",
                "demo.cpp": "C++",
            },
        )

    def test_scan_and_display_limits(self):
        for n in range(10):
            (self.workspace / f"{n}.html").touch()
        for name, count in [("_SCAN_LIMIT", 3), ("_DISPLAY_LIMIT", 4)]:
            with self.subTest(name), patch.object(build_shelf, name, count):
                data = build_shelf.snapshot(self.agent)
                self.assertTrue(data["limited"])
                self.assertEqual(len(data["builds"]), count)

    def test_scan_skips_asset_validation_but_still_counts_assets_and_checks_directories(self):
        assets = self.workspace / "assets"
        assets.mkdir()
        for n in range(40):
            (assets / f"image_{n}.png").touch()
        # An extension must not stop a real directory from being checked.
        for directory in ("folder.png", "excluded"):
            folder = self.workspace / directory
            folder.mkdir()
            (folder / "app.py").touch()
        (self.workspace / "Demo.JARVIS.JSON").touch()
        checked = set()

        def include(path):
            checked.add(str(path))
            return path.name != "excluded"

        items, _, limited = build_shelf._scan(self.tools.files, set(), include=include)
        self.assertFalse(limited)
        self.assertEqual(
            {path: language for _, path, language in items},
            {"folder.png/app.py": "Python", "Demo.JARVIS.JSON": "AI app"},
        )
        self.assertEqual(
            checked, {"assets", "folder.png", "folder.png/app.py", "excluded", "Demo.JARVIS.JSON"}
        )
        with patch.object(build_shelf, "_SCAN_LIMIT", 12):
            self.assertTrue(build_shelf._scan(self.tools.files, set(), include=include)[2])

    def test_preview_reopens_only_the_selected_source_inside_the_display_limit(self):
        for n in range(100):
            (self.workspace / f"{n}.py").write_text("print(1)")
        files = self.tools.files
        for item in self.list()[::99]:
            with patch.object(files, "opened", wraps=files.opened) as opened:
                result = build_shelf.preview(self.agent, item["id"])
            self.assertEqual(result["lines"], ["print(1)"])
            sources = [c.args[0] for c in opened.call_args_list if c.args[0].endswith(".py")]
            # One pinned read followed by the live path recheck.
            self.assertEqual(sources, [item["entry"], item["entry"]])

    def test_selection_handles_unreadable_items_at_the_display_limit(self):
        older = self.workspace / "older.py"
        older.write_text("saved")
        os.utime(older, (1, 1))
        key = self.list()[0]["id"]
        newer = self.workspace / "newer.py"
        newer.write_text("unreadable")
        opened = self.tools.files.opened

        def deny_newer(path, *args):
            if path == newer.name:
                raise PermissionError
            return opened(path, *args)

        with patch.object(build_shelf, "_DISPLAY_LIMIT", 1):
            with patch.object(self.tools.files, "opened", side_effect=deny_newer):
                self.assertEqual([item["id"] for item in self.list()], [key])
                self.assertEqual(build_shelf.preview(self.agent, key)["lines"], ["saved"])
            with self.assertRaisesRegex(ValueError, "Refresh"):
                build_shelf.preview(self.agent, key)

    def test_selection_window_matches_inventory_when_timestamps_tie(self):
        for n in range(32):
            source = self.workspace / f"{n:02}.rs"
            source.write_text(str(n))
            os.utime(source, (10, 10))
        all_items = self.list()
        with patch.object(build_shelf, "_DISPLAY_LIMIT", 3):
            self.assertEqual(self.list(), all_items[:3])
            for item in all_items[:3]:
                self.assertEqual(build_shelf.preview(self.agent, item["id"])["id"], item["id"])
            with self.assertRaisesRegex(ValueError, "Refresh"):
                build_shelf.preview(self.agent, all_items[3]["id"])

    def test_selection_rechecks_a_file_replaced_after_discovery(self):
        entry = self.workspace / "entry.py"
        entry.write_text("old")
        key = self.list()[0]["id"]
        opened = self.tools.files.opened

        def replace_file(path, *args):
            if path == entry.name:
                entry.unlink()
                entry.write_text("new")
            return opened(path, *args)

        with (
            patch.object(self.tools.files, "opened", side_effect=replace_file),
            patch.object(build_shelf, "_source") as read,
            self.assertRaisesRegex(ValueError, "Refresh"),
        ):
            build_shelf.preview(self.agent, key)
        read.assert_not_called()

    def test_reuse_receipts_only_until_next_commit_and_rehash_on_file_changes(self):
        entry = self.workspace / "main.py"
        entry.write_text("print(1)")
        self.receipt(entry, kind="script")
        with patch.object(build_shelf, "_load_checks", wraps=build_shelf._load_checks) as load:
            item = self.list()[0]
            self.assertTrue(build_shelf.preview(self.agent, item["id"])["check"]["success"])
            entry.write_text("print(2)")
            self.assertIsNone(self.list()[0]["check"])
            self.assertEqual(load.call_count, 1)
            self.receipt(entry, kind="test", ok=False)
            self.assertEqual(self.list()[0]["check"], dict(kind="test", success=False))
            self.assertEqual(load.call_count, 2)
            self.receipt(entry, kind="none")
            self.assertIsNone(self.list()[0]["check"])
            self.assertEqual(load.call_count, 3)

    def test_receipt_requires_completed_host_evidence_for_current_bytes(self):
        path = self.workspace / "app.py"
        path.write_text("print(1)")
        self.receipt(path, status="cancelled")
        self.receipt(path, role="user")
        self.receipt(path, partial=True)
        self.receipt(path, tool_calls=[{"command": "never"}])
        self.assertIsNone(self.list()[0]["check"])
        self.receipt(path, kind="script", ok=True, thinking="x" * 70_000)
        self.assertEqual(self.list()[0]["check"], {"kind": "script", "success": True})
        path.write_text("print(2)")
        self.assertIsNone(self.list()[0]["check"])
        self.receipt(path, kind="test", ok=False)
        self.assertEqual(self.list()[0]["check"], {"kind": "test", "success": False})
        self.receipt(path, kind="none", ok=False)
        self.assertIsNone(self.list()[0]["check"])

    def test_unsupported_or_oversize_check_never_shows_pass(self):
        path = self.workspace / "main.rs"
        path.write_text("fn main() {}")
        for fake in [dict(kind="unsupported"), dict(ok=1), dict(ok="false")]:
            self.receipt(path, **fake)
            self.assertIsNone(self.list()[0]["check"])
        path.write_bytes(b"x" * (512 * 1024 + 1))
        self.receipt(path)
        self.assertIsNone(self.list()[0]["check"])

    def test_stale_selection_or_link_never_reaches_desktop(self):
        path = self.workspace / "index.html"
        path.write_text("v1")
        key = self.list()[0]["id"]
        with patch("jarvis.build_shelf._show_folder") as show:
            path.write_text("v2")
            with self.assertRaisesRegex(ValueError, "Refresh"):
                build_shelf.reveal(self.agent, key)
            path.unlink()
            path.symlink_to(self.settings.database)
            with self.assertRaisesRegex(ValueError, "Refresh"):
                build_shelf.reveal(self.agent, key)
            show.assert_not_called()

    def test_source_preview_identity_and_matching_check(self):
        source = self.workspace / "script.py"
        source.write_bytes(b"\xef\xbb\xbfprint(1)\r\n\r\nprint(2)\n")
        key = self.list()[0]["id"]
        # A receipt can be added after inventory, so don't trust the old badge.
        self.receipt(source, kind="script", ok=False)
        preview = build_shelf.preview(self.agent, key)
        self.assertEqual(preview["check"], dict(kind="script", success=False))
        self.assertEqual(preview["lines"], ["print(1)", "", "print(2)"])
        self.assertFalse(preview["truncated"])
        self.receipt(source, kind="script", ok=True)
        self.assertTrue(build_shelf.preview(self.agent, key)["check"]["success"])
        old = source.stat()
        source.write_bytes(source.read_bytes().replace(b"print(2)", b"print(3)"))
        os.utime(source, ns=(old.st_atime_ns, old.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, "Refresh"):
            build_shelf.preview(self.agent, key)
        self.assertIsNone(build_shelf.preview(self.agent, self.list()[0]["id"])["check"])

    def test_preview_budget_binary_and_directional_text(self):
        source = self.workspace / "index.html"

        def preview(data):
            source.write_bytes(data)
            return build_shelf.preview(self.agent, self.list()[0]["id"])

        self.assertEqual(preview(b"")["lines"], [])
        self.assertEqual(preview("fo\u202eo".encode())["lines"], ["fo\\u202eo"])
        for data in (b"\x00binary", b"\x01", b"\xff", b"\x1b[31m"):
            with self.assertRaisesRegex(ValueError, "UTF-8"):
                preview(data)
        limit = build_shelf._PREVIEW_LINES
        lines = b"abc\n" * limit
        self.assertFalse(preview(lines)["truncated"])
        partial = preview(lines + b"PRIVATE")
        self.assertTrue(partial["truncated"])
        self.assertEqual(partial["lines"], ["abc"] * limit)
        budget = build_shelf._PREVIEW_BYTES
        raw = b"a" * (budget - 1)
        with patch("jarvis.build_shelf.os.pread", wraps=os.pread) as read:
            partial = preview(raw + "🦊".encode() + b"more" * budget)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(read.call_args.args[1:], (budget, 0))
        self.assertTrue(partial["truncated"])
        self.assertEqual(partial["lines"], [raw.decode()])

    def test_preview_revalidates_ancestor_and_links_during_read(self):
        folder = self.workspace / "sub"
        folder.mkdir()
        path = folder / "main.rs"
        path.write_text("version 1")
        key = self.list()[0]["id"]
        real_read = os.pread

        def replace_ancestor(fd, size, offset):
            folder.rename(self.workspace / "moved")
            folder.mkdir()
            path.write_text("version 2")
            return real_read(fd, size, offset)

        with patch("jarvis.build_shelf.os.pread", side_effect=replace_ancestor):
            with self.assertRaisesRegex(ValueError, "Refresh"):
                build_shelf.preview(self.agent, key)
        key = next(row["id"] for row in self.list() if row["entry"] == "sub/main.rs")
        outside = self.root / "private"
        outside.write_text("SECRET")
        for change in (path.symlink_to, path.hardlink_to):
            path.unlink()
            change(outside)
            with self.assertRaisesRegex(ValueError, "Refresh"):
                build_shelf.preview(self.agent, key)

    def test_preview_denies_unlisted_or_newly_protected_entries(self):
        source = self.workspace / "Games" / "project.godot"
        source.parent.mkdir()
        source.write_text('[application]\nconfig/name="Demo"')
        key = self.list()[0]["id"]
        preview = build_shelf.preview(self.agent, key)
        self.assertEqual(preview["lines"], ["[application]", 'config/name="Demo"'])
        self.assertIsNone(preview["check"])
        with patch("jarvis.build_shelf._DISPLAY_LIMIT", 0):
            with self.assertRaisesRegex(ValueError, "Refresh"):
                build_shelf.preview(self.agent, key)
        self.agent.settings = replace(self.settings, import_inbox=source.parent)
        with self.assertRaisesRegex(ValueError, "Refresh"):
            build_shelf.preview(self.agent, key)


class BrowserShelf(unittest.TestCase):
    def setUp(self):
        self.fixture = f = test_release.WebTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.addCleanup(f.tearDown)
        self.request = f.request
        self.file = f.workspace / "$(unsupported).rs"
        self.file.write_text("not for transfer")
        self.url = "/api/builds/reveal"

    def test_edit_confirmation_checks_current_id_without_another_preview(self):
        item = json.loads(self.request("/api/builds")[1])["builds"][0]
        url, body = "/api/builds/confirm", {"id": item["id"]}
        with patch("jarvis.build_shelf._source", side_effect=AssertionError("duplicate preview")):
            code, data, headers = self.request(url, body)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(data), {**body, "entry": self.file.name})
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(self.request(url, {**body, "path": "demo.py"})[0], 400)
            auth = {"Authorization": "Bearer " + self.fixture.app.agent_token}
            self.assertEqual(self.request(url, body, auth)[0], 403)
            self.fixture.tools.policy = "read-only"
            self.assertEqual(self.request(url, body)[0], 403)
            self.fixture.tools.policy = "ask"
            self.file.write_text("different source")
            self.assertEqual(self.request(url, body)[0], 400)

    def test_browser_must_explicitly_request_one_listed_preview(self):
        key = json.loads(self.request("/api/builds")[1])["builds"][0]["id"]
        url = "/api/builds/preview"
        body = {"id": key}
        for headers in (
            {"Authorization": "Bearer " + self.fixture.app.agent_token},
            {"Origin": "https://example.org"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            self.assertEqual(self.request(url, body, headers)[0], 403)
        for bad in ({}, {"id": 1}, {"id": "../x"}, {"id": "0" * 64}, {**body, "path": "a.py"}):
            self.assertEqual(self.request(url, bad)[0], 400)
        self.assertEqual(self.request(url)[0], 404)
        self.fixture.tools.policy = "read-only"
        with patch("jarvis.build_shelf.subprocess.run") as run:
            status, raw, headers = self.request(url, body)
            run.assert_not_called()
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("application/json", headers["Content-Type"])
        self.assertEqual(json.loads(raw)["lines"], ["not for transfer"])
        self.assertEqual(self.file.read_text(), "not for transfer")
        self.assertNotIn("not for transfer", str(self.fixture.db.recent_audit()))

    def test_reveal_sends_only_a_pinned_descriptor_to_desktop_and_logs_request(self):
        status, data, headers = self.request("/api/builds")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertNotIn(b"not for transfer", data)
        item = json.loads(data)["builds"][0]

        def inspect(argv, **kwargs):
            self.assertEqual(argv[0], "/usr/bin/gdbus")
            self.assertIn("org.freedesktop.portal.OpenURI.OpenDirectory", argv)
            self.assertNotIn(self.file.name, " ".join(argv))
            self.assertFalse(kwargs.get("shell"))
            (fd,) = kwargs["pass_fds"]
            self.assertEqual(os.fstat(fd).st_ino, self.file.stat().st_ino)
            self.assertLessEqual(kwargs["timeout"], 4)

        with patch("jarvis.build_shelf.subprocess.run", side_effect=inspect) as run:
            self.assertEqual(self.request(self.url, {"id": item["id"]})[0], 200)
            run.assert_called_once()
        log = self.fixture.db.recent_audit()
        rows = [row for row in log if row["tool_name"] == "build_reveal"]
        self.assertEqual([row["success"] for row in rows], [1])
        self.assertNotIn(self.file.name, str(rows))

    def test_no_agent_client_raw_paths_or_read_only_side_effects(self):
        item = json.loads(self.request("/api/builds")[1])["builds"][0]
        auth = {"Authorization": "Bearer " + self.fixture.app.agent_token}
        self.assertEqual(self.request("/api/builds", headers=auth)[0], 403)
        with patch("jarvis.build_shelf._show_folder") as show:
            body = {"id": item["id"]}
            self.assertEqual(self.request(self.url, body, auth)[0], 403)
            self.assertEqual(
                self.request(self.url, body, {"Origin": "https://example.org"})[0], 403
            )
            self.assertEqual(self.request(self.url)[0], 404)
            for bad in [
                {"id": "../x"},
                {"id": 1},
                {"id": "c" * 64},
                {**body, "path": str(self.file)},
            ]:
                self.assertEqual(self.request(self.url, bad)[0], 400)
            self.fixture.tools.policy = "read-only"
            self.assertFalse(json.loads(self.request("/api/builds")[1])["reveal"])
            self.assertEqual(self.request(self.url, body)[0], 403)
            show.assert_not_called()

    def test_desktop_failure_is_visible_without_leaking_process_details(self):
        item = json.loads(self.request("/api/builds")[1])["builds"][0]
        with patch(
            "jarvis.build_shelf.subprocess.run", side_effect=subprocess.TimeoutExpired("secret", 4)
        ):
            status, body, _ = self.request(self.url, {"id": item["id"]})
            self.assertEqual(status, 400)
            self.assertIn("Copy the path", json.loads(body)["error"])
            self.assertNotIn(b"secret", body)
            self.assertFalse(self.fixture.db.recent_audit()[0]["success"])
