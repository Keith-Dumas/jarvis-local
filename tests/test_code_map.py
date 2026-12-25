"""Only disposable source fixtures and a synthetic JARVIS profile are used."""

import json
import os
import threading
import unittest
from dataclasses import replace
from unittest.mock import patch

import test_release

from jarvis import build_shelf, code_map


class SourceMap(test_release.Fixture):
    def lookup(self, **kwargs):
        return code_map.lookup(self.tools, settings=self.agent.settings, **kwargs)

    def file(self, path, text="def hidden(): pass"):
        f = self.workspace / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        return f

    def test_names_lines_and_imports_ranked_without_source_or_execution(self):
        self.file(
            "toolkit/library.py",
            '''"""def fictitious(): pass"""
from .records import Item
import os.path, typing as t
class Queue:
    async def lookup(self, key="EXAMPLE"):
        return Item()
raise RuntimeError("EXAMPLE")
''',
        )
        self.file("toolkit/client.py", "from library import lookup")
        self.file("toolkit/lookup.ts", "const value = 'EXAMPLE';")
        self.file("other/lookup.py", "def lookup(): pass")
        result = self.lookup(path="toolkit")
        self.assertEqual(result["scanned"], 3)
        self.assertFalse(result["limited"])
        self.assertNotIn("EXAMPLE", json.dumps(result))
        self.assertNotIn("fictitious", json.dumps(result))
        entry = next(item for item in result["files"] if item["path"].endswith("library.py"))
        self.assertEqual(
            entry["symbols"], [{"name": "Queue", "line": 4}, {"name": "lookup", "line": 5}]
        )
        self.assertEqual(
            [i["name"] for i in entry["imports"]], [".records.Item", "os.path", "typing"]
        )
        matches = self.lookup(path="toolkit", query="LOOKUP")["files"]
        self.assertEqual(matches[0]["path"], "toolkit/library.py")
        self.assertIn("toolkit/client.py", [item["path"] for item in matches])
        self.assertEqual(self.lookup(path="toolkit/client.py", query="Queue")["files"], [])
        self.assertEqual(self.lookup(query="EXAMPLE")["files"], [])

    def test_common_web_and_rust_hints(self):
        self.file(
            "a.rs", "// fn hidden()\npub struct Index;\nuse crate::helper;\npub async fn load() {}"
        )
        self.file(
            "a.tsx",
            """import {Box} from './panels';
export interface Field {}
/*
function hidden(){}
*/
export const show = (s) => s;
""",
        )
        self.file(
            "a.mjs",
            """const a = require("pkg");
export async function openPanel(){}
const b = `notes
function hidden(){}
`;
""",
        )
        self.file("fake.jarvis.json")
        self.file("game/project.godot")
        result = self.lookup()
        self.assertEqual(result["scanned"], 3)
        rows = {f["path"]: f for f in result["files"]}
        for path, symbols, imported in [
            ("a.rs", ["Index", "load"], "crate::helper"),
            ("a.tsx", ["Field", "show"], "./panels"),
            ("a.mjs", ["openPanel"], "pkg"),
        ]:
            self.assertEqual([s["name"] for s in rows[path]["symbols"]], symbols)
            self.assertEqual(rows[path]["imports"][0]["name"], imported)

    def test_exact_names_survive_clipping_with_source_order_for_ties(self):
        self.file(
            "game.py",
            "".join(f"import render{i}\ndef render{i}(): pass\n" for i in range(10))
            + "import render\ndef render(): pass\n",
        )
        result = self.lookup(query="RENDER")
        self.assertTrue(result["limited"])
        [match] = result["files"]
        [overview] = self.lookup()["files"]
        for kind, line in (("symbols", 22), ("imports", 21)):
            self.assertEqual(match[kind][0], {"name": "render", "line": line})
            self.assertEqual(match[kind][1:], overview[kind][:5])
            self.assertEqual(overview[kind][0]["name"], "render0")

    def test_old_named_file_gets_priority_without_bypassing_budget_or_identity(self):
        names = ["recent.py", "render_more.py", "pkg/render.py"]
        visible = {name: build_shelf._key(name, self.file(name).stat()) for name in names}
        with patch.object(code_map, "_FILES", 1):
            [recent] = self.lookup(visible=visible)["files"]
            self.assertEqual(recent["path"], names[0])
            result = self.lookup(visible=visible, query="render")
            self.assertTrue(result["limited"])
            self.assertEqual(result["scanned"], 1)
            [item] = result["files"]
            self.assertEqual(item["path"], names[-1])
            self.assertEqual(item["id"], visible[names[-1]])
            self.file(names[-1], "def replaced(): pass")
            self.assertEqual(self.lookup(visible=visible, query="render")["files"], [])

    def test_python_lexer_skips_data_and_finishes_last_multiline_statement(self):
        self.file("data.py", "NAMES = ['example'] * 10\n" * 100)
        with patch.object(code_map.tokenize, "generate_tokens") as lexer:
            [item] = self.lookup()["files"]
            self.assertEqual(item["symbols"], [])
            lexer.assert_not_called()
        self.file(
            "client.py",
            "class Screen: pass\nfrom pkg import (\n    Draw,\n    Reset,\n)\n"
            + "VALUES = [1, 2]\n" * 100,
        )
        [client] = self.lookup(path="client.py")["files"]
        self.assertEqual(client["symbols"], [{"name": "Screen", "line": 1}])
        self.assertEqual(
            client["imports"],
            [{"name": "pkg.Draw", "line": 3}, {"name": "pkg.Reset", "line": 4}],
        )

    def test_js_module_hints_do_not_expose_literals_or_comments(self):
        self.file(
            "app.js",
            """export const hint = "from 'fake'";
const label = "let x = require('fake')";
export const foo = 42; // from 'fake'
/*
import 'fake'; */ const next = 12;
import 'real';
export {Frame} from './ui';
const check = require('inspect');
""",
        )
        [item] = self.lookup()["files"]
        self.assertEqual(
            item["imports"],
            [
                {"name": "real", "line": 6},
                {"name": "./ui", "line": 7},
                {"name": "inspect", "line": 8},
            ],
        )

    def test_private_files_inbox_traversal_and_links_do_not_reach_parser(self):
        for path in (
            "node_modules/lib.js",
            ".config/mod.py",
            "credentials.py",
            "api-key.ts",
            "private/one.rs",
            "my-secrets/web.ts",
            "docs/drop/tool.py",
        ):
            self.file(path)
        self.agent.settings = replace(self.settings, import_inbox=self.workspace / "docs/drop")
        source = self.file("secrets.py")
        (self.workspace / "hard.rs").hardlink_to(source)
        (self.workspace / "link.py").symlink_to(source)
        (self.workspace / "alias").symlink_to(source.parent)
        os.mkfifo(self.workspace / "pipe.py")
        with patch.object(code_map, "_parse", side_effect=AssertionError("unexpected file read")):
            self.assertEqual(self.lookup()["scanned"], 0)
            for path in (
                "..",
                "/tmp",
                ".config",
                "secrets.py",
                "node_modules/lib.js",
                "credentials.py",
                "alias",
                "hard.rs",
                "pipe.py",
                "link.py",
                "docs/drop/tool.py",
                "docs/drop",
            ):
                with self.subTest(path=path), self.assertRaises((PermissionError, ValueError)):
                    self.lookup(path=path)
            self.agent.settings = replace(self.settings, import_inbox=self.workspace)
            with self.assertRaises(PermissionError):
                self.lookup()

    def test_cached_names_only_with_same_file_version(self):
        f = self.file("safe.py", "def a(): return 'VALUE'")
        with patch.object(code_map.os, "pread", wraps=os.pread) as read:
            first = self.lookup()
            self.assertTrue(first["files"])
            self.assertEqual(self.lookup(), first)
            self.assertEqual(read.call_count, 1)
            self.assertNotIn("VALUE", repr(code_map._CACHE))
            old = f.stat()
            f.write_text("def b(): return 'VALUE'")
            os.utime(f, ns=(old.st_atime_ns, old.st_mtime_ns))
            self.assertEqual(self.lookup()["files"][0]["symbols"][0]["name"], "b")
            self.assertEqual(read.call_count, 2)
            (self.workspace / "extra.py").hardlink_to(f)
            self.assertFalse(self.lookup()["files"])

    def test_replaced_ancestor_during_parse_returns_no_stale_names(self):
        f = self.file("app/main.py")
        real = os.pread

        def switch(fd, n, offset):
            f.parent.rename(self.workspace / "old")
            self.file("app/main.py", "def different(): pass")
            return real(fd, n, offset)

        with patch.object(code_map.os, "pread", side_effect=switch):
            result = self.lookup()
        self.assertFalse(result["files"])
        self.assertTrue(result["limited"])

    def test_limits_on_invalid_and_oversized_sources(self):
        for i in range(10):
            self.file(f"a{i}.py", "abc\x00" * 10)
        with (
            patch.object(code_map, "_TOTAL", 80),
            patch.object(code_map.os, "pread", wraps=os.pread) as read,
        ):
            result = self.lookup()
            self.assertEqual(result["scanned"], 0)
            self.assertTrue(result["limited"])
            self.assertEqual(read.call_count, 2)
        with patch.object(code_map, "_PER_FILE", 10), patch.object(code_map.os, "pread") as read:
            self.assertTrue(self.lookup()["limited"])
            read.assert_not_called()
        for i in range(12):
            self.file(f"valid{i}.py", "def check(): pass")
        self.assertEqual(len(self.lookup()["files"]), 8)
        self.assertTrue(self.lookup()["limited"])
        self.file("long.py", "".join(f"def example{i}(): pass\n" for i in range(42)))
        focused = self.lookup(path="long.py", query="example41")
        self.assertEqual(focused["files"][0]["symbols"], [{"name": "example41", "line": 42}])

    def test_invalid_arguments_and_cancellation(self):
        for bad in (
            {"path": ""},
            {"path": True},
            {"query": None},
            {"query": "a" * 121},
            {"query": "\x00"},
        ):
            with self.assertRaises(ValueError):
                self.lookup(**bad)
        cancel = threading.Event()
        cancel.set()
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.lookup(cancel=cancel)


class BrowserCodeMap(unittest.TestCase):
    def test_only_local_session_visible_sources_and_exact_query(self):
        f = test_release.WebTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.addCleanup(f.tearDown)
        (f.workspace / "api.py").write_text("class Client: pass # PRIVATE")
        (f.workspace / "secrets.py").write_text("class Client: pass")
        endpoint = "/api/builds/map"
        f.tools.policy = "read-only"
        req = {"query": "client"}
        for headers in [
            {"Authorization": "Bearer " + f.app.agent_token},
            {"Origin": "https://example.org"},
        ]:
            self.assertEqual(f.request(endpoint, req, headers)[0], 403)
        for body in (
            {"query": "client", "path": "outside"},
            {},
            {"query": []},
            {"query": "x" * 121},
        ):
            self.assertEqual(f.request(endpoint, body)[0], 400)
        status, body, _ = f.request(endpoint, req)
        self.assertEqual(status, 200, body)
        self.assertNotIn(b"PRIVATE", body)
        [item] = json.loads(body)["files"]
        self.assertEqual(item["path"], "api.py")
        self.assertNotIn("workspace", json.loads(body))
        self.assertEqual(build_shelf.preview(f.agent, item["id"])["entry"], "api.py")
        with patch.object(build_shelf, "_DISPLAY_LIMIT", 0):
            self.assertFalse(json.loads(f.request(endpoint, req)[1])["files"])
