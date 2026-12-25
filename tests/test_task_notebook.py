"""Disposable storage and HTTP checks for explicitly saved agent drafts."""

import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_release

from jarvis import task_notebook as notes
from jarvis.web import WebApp

URL = "/api/task-notebook"
DRAFT = dict(title="Fictional index", prompt="Write a test for a sort index.", answer="")


class Storage(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.app = WebApp(self.agent, "synthetic-service-auth" * 3)
        self.path = self.root / notes.FILE

    def save(self, **values):
        return notes.save(self.app, {**DRAFT, **values})["id"]

    def test_save_restart_and_delete(self):
        self.assertEqual(notes.listing(self.settings)["items"], [])
        self.assertFalse(self.path.exists())
        first = self.save()
        second = self.save(prompt="☃ <img>\nsecond line", answer="A saved reply.")
        self.assertNotEqual(first, second)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.stat().st_nlink, 1)
        self.assertEqual(list(self.root.glob(".saved-tasks-*")), [])
        items = notes.listing(replace(self.settings))["items"]
        self.assertEqual([row["id"] for row in items], [second, first])
        self.assertEqual(items[0]["prompt"], "☃ <img>\nsecond line")
        self.assertEqual(items[1]["answer"], "")
        self.assertEqual(set(items[0]), {"prompt", "title", "answer", "saved", "id"})
        self.assertEqual(notes.remove(self.settings, second, True), {"deleted": True})
        self.assertNotIn(b"A saved reply", self.path.read_bytes())
        with self.assertRaises(ValueError):
            notes.remove(self.settings, second, True)
        self.assertEqual(notes.listing(self.settings)["items"], items[1:])
        self.assertEqual(list(self.workspace.iterdir()), [])
        self.assertEqual(self.db.conversations(), [])
        self.assertEqual(self.db.list_memories(), [])
        self.assertEqual(self.db.recent_audit(), [])

    def test_typed_limits_and_fields(self):
        for invalid in [
            dict(title=""),
            dict(title="\n"),
            dict(title="a\nb"),
            dict(title="x" * 101),
            dict(prompt=" \t"),
            dict(prompt="p" * 12001),
            dict(prompt="\x00"),
            dict(answer=False),
            dict(answer="x" * 32769),
            dict(prompt="\udbff"),
            dict(token="outside"),
            dict(prompt=123),
            dict(answer={"tool": "call"}),
            dict(approved=True),
        ]:
            with self.subTest(invalid=list(invalid)), self.assertRaises(ValueError):
                self.save(**invalid)
        self.assertFalse(self.path.exists())
        self.save(title="t" * 100, prompt="🪁" * 12000, answer="a" * 32768)

    def test_common_and_live_credentials_never_echoed(self):
        app = self.app
        phone_key = "example-personal-code-123"
        session = SimpleNamespace(connection={"key": phone_key})
        app._iphone_agent = Mock(current=lambda: session)
        for value in (
            app.token,
            app.agent_token,
            phone_key,
            "password: example1",
            "Authorization: Basic ZmFrZTpwYXNz",
            r"{\"token\":\"example\"}",
            'api_key="example2"',
            "sk-" + "a" * 34,
            "ghp_" + "b" * 20,
            "Bearer " + "c" * 25,
            "-----BEGIN RSA " + "PRIVATE KEY-----",
        ):
            for field in ["title", "prompt", "answer"]:
                with self.subTest(field=field), self.assertRaises(ValueError) as exc:
                    self.save(**{field: value})
                self.assertNotIn(value, str(exc.exception))
        self.assertFalse(self.path.exists())

    def test_directory_controls_and_no_workspace_overlap(self):
        symlink = self.root / "linked"
        symlink.symlink_to(self.root, target_is_directory=True)
        for settings in [
            replace(self.settings, workspace=self.root),
            replace(self.settings, import_inbox=self.root),
            replace(self.settings, home=symlink),
        ]:
            with self.assertRaises(ValueError):
                notes.listing(settings)
        self.root.chmod(0o777)
        with self.assertRaises(ValueError):
            self.save()
        self.assertFalse(self.path.exists())

    def test_inherited_group_write_requires_private_parent(self):
        parent = self.root / "share"
        home = parent / "jarvis"
        home.mkdir(parents=True)
        parent.chmod(0o700)
        home.chmod(0o775)
        settings = replace(self.settings, home=home)
        with patch.object(self.app.agent, "settings", settings):
            key = self.save()
            self.assertEqual(notes.listing(settings)["items"][0]["id"], key)
            self.assertEqual((home / notes.FILE).stat().st_mode & 0o777, 0o600)
            self.assertEqual(home.stat().st_mode & 0o777, 0o775)
            parent.chmod(0o755)
            with self.assertRaises(ValueError):
                self.save()
            parent.chmod(0o700)
            home.chmod(0o777)
            with self.assertRaises(ValueError):
                self.save()

    def test_refuse_links_fifo_and_permissions(self):
        source = self.root / "outside"
        source.write_text("sensitive")
        source.chmod(0o600)
        self.path.symlink_to(source)
        for mode in ("symlink", "hardlink", "fifo", "public"):
            if mode == "hardlink":
                self.path.hardlink_to(source)
            if mode == "fifo":
                os.mkfifo(self.path, 0o600)
            if mode == "public":
                self.save()
                self.path.chmod(0o644)
            with self.subTest(mode=mode):
                with self.assertRaises(ValueError):
                    self.save()
                with self.assertRaises(ValueError):
                    notes.listing(self.settings)
                self.assertEqual(source.read_text(), "sensitive")
            self.path.unlink()

    def test_corrupt_or_unrecognized_kept_untouched(self):
        self.save()
        row = notes.listing(self.settings)["items"][0]
        for raw in (
            b"{",
            b'{"items":[],"version":2}',
            b'{"items":[],"items":[],"version":1}',
            notes._encode([row, row]),
            notes._encode([{**row, "mode": "solo"}]),
            notes._encode([{**row, "saved": "yesterday"}]),
            b"\xff",
            b"x" * (notes.MAX_BYTES + 1),
        ):
            self.path.write_bytes(raw)
            with self.assertRaisesRegex(ValueError, "unavailable"):
                self.save()
            self.assertEqual(self.path.read_bytes(), raw)

    def test_serializes_saves_and_preserves_all_successful_records(self):
        with ThreadPoolExecutor(max_workers=5) as pool:
            ids = list(pool.map(lambda i: self.save(title=f"task {i}"), range(24)))
        self.assertEqual(set(ids), {row["id"] for row in notes.listing(self.settings)["items"]})
        self.assertEqual(len(set(ids)), 24)

    def test_stuck_directory_lock_returns_recoverable_error(self):
        with (
            patch.object(notes.fcntl, "flock", side_effect=BlockingIOError),
            patch.object(notes, "time", SimpleNamespace(monotonic=Mock(side_effect=[100, 103]))),
            self.assertRaisesRegex(ValueError, "busy"),
        ):
            self.save()
        self.assertFalse(self.path.exists())
        self.save()

    def test_storage_limits_and_io_failure_do_not_replace_original(self):
        self.save()
        before = self.path.read_bytes()
        for ctx in (
            patch.object(notes, "MAX_TASKS", 1),
            patch.object(notes, "MAX_BYTES", len(before) + 1),
            patch.object(notes.os, "replace", side_effect=OSError("synthetic I/O failure")),
        ):
            with ctx, self.assertRaises(ValueError):
                self.save()
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(list(self.root.glob(".saved-tasks-*")), [])


class Api(unittest.TestCase):
    def setUp(self):
        self.fixture = f = test_release.WebTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.addCleanup(f.tearDown)
        self.request = f.request

    def test_protected_routes_no_read_by_worker_cross_origin_or_query(self):
        for headers in [
            {"Authorization": "Bearer " + self.fixture.app.agent_token},
            {"Authorization": ""},
            {"Sec-Fetch-Site": "cross-site"},
            {"Origin": "https://example.org"},
        ]:
            for path, body in [
                (URL, None),
                (URL, DRAFT),
                (URL + "/delete", {"id": "a" * 32, "confirm": True}),
            ]:
                with self.subTest(path=path, method=body is None):
                    self.assertEqual(self.request(path, body, headers)[0], 403)
        self.assertEqual(self.request(URL + "?q=private")[0], 403)
        self.assertEqual(self.request(URL + "/delete")[0], 404)
        self.assertFalse((self.fixture.root / notes.FILE).exists())

    def test_save_explicit_minimal_payload_confirm_exact_id(self):
        response, raw, headers = self.request(URL, {"title": "T", "prompt": "hello"})
        self.assertEqual(response, 201)
        self.assertEqual(headers["Cache-Control"], "no-store")
        key = json.loads(raw)["id"]
        status, raw, headers = self.request(URL)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(json.loads(raw)["items"][0]["answer"], "")
        delete = URL + "/delete"
        for confirm in (0, 1, "true", False, None):
            self.assertEqual(self.request(delete, dict(id=key, confirm=confirm))[0], 400)
        self.assertEqual(self.request(delete, dict(id="0" * 32, confirm=True))[0], 400)
        self.assertEqual(self.request(delete, dict(id=key, confirm=True))[0], 200)
        self.assertEqual(json.loads(self.request(URL)[1])["items"], [])

    def test_reject_permissions_routes_and_tokens(self):
        for extra in [
            {"mode": "lead"},
            {"allow_tools": True},
            {"id": "a" * 32},
            {"raw": {}},
            {"prompt": self.fixture.app.token},
            {"answer": self.fixture.app.agent_token},
        ]:
            status, raw, _ = self.request(URL, {**DRAFT, **extra})
            self.assertEqual(status, 400)
            self.assertNotIn(self.fixture.app.token.encode(), raw)
            self.assertNotIn(self.fixture.app.agent_token.encode(), raw)
        self.assertFalse((self.fixture.root / notes.FILE).exists())
