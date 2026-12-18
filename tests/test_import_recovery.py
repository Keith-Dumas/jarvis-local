from __future__ import annotations

import fcntl
import http.client
import json
import threading
from dataclasses import replace
from unittest.mock import patch
from urllib.parse import quote

import test_release

from jarvis.import_service import ImportService
from jarvis.library_backup import backup_library, restore_library
from jarvis.web import LocalServer, WebApp


class LibraryRecoveryTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.service = ImportService(self.settings, self.db)
        self.note = self.root / "notes.md"
        self.note.write_text("Cedar recovery evidence")
        self.batch = self.service.import_path(self.note)

    def test_restore_rebuilds_views_and_handles_uri_characters(self):
        backup = self.root / "backup #1?"
        backup_library(self.settings, backup)
        destination = self.root / "restored"
        restored = restore_library(backup, destination)
        self.assertEqual(restored, destination / "jarvis.sqlite3")
        views = list((destination / "imports" / "organized").rglob("*.md"))
        self.assertEqual(len(views), 1)
        self.assertIn("Cedar recovery evidence", views[0].read_text())
        self.assertEqual(views[0].stat().st_mode & 0o777, 0o600)

    def test_busy_backup_does_not_reserve_destination_or_overwrite(self):
        destination = self.root / "backup"
        with (self.service.root / "import.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                backup_library(self.settings, destination)
        self.assertFalse(destination.exists())
        backup_library(self.settings, destination)
        manifest = (destination / "manifest.json").read_bytes()
        with self.assertRaises(FileExistsError):
            backup_library(self.settings, destination)
        self.assertEqual((destination / "manifest.json").read_bytes(), manifest)
        dangling = self.root / "backup-alias"
        dangling.symlink_to(self.root / "not-created")
        with self.assertRaises(FileExistsError):
            backup_library(self.settings, dangling)
        self.assertFalse((self.root / "not-created").exists())

    def test_backup_rejects_inbox_alias_and_restore_keeps_existing_destination(self):
        alias = self.root / "inbox-alias"
        alias.symlink_to(self.settings.inbox, target_is_directory=True)
        with self.assertRaises(ValueError):
            backup_library(self.settings, alias / "backup")
        backup = self.root / "backup"
        backup_library(self.settings, backup)
        destination = self.root / "existing"
        destination.mkdir()
        marker = destination / "valuable.txt"
        marker.write_text("Keep this")
        with self.assertRaises(ValueError):
            restore_library(backup, destination)
        self.assertEqual(marker.read_text(), "Keep this")


class ImportDownloadTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.agent.settings = replace(self.settings, import_watch=False)
        self.app = WebApp(self.agent, "t" * 40)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.note = self.root / "Robin résumé #1.txt"
        self.note.write_bytes(b"Retained original content")
        self.batch = self.app.imports.import_path(self.note)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        super().tearDown()

    def request(self, path, body=None, *, authenticated=True, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        supplied = {"Content-Type": "application/json", **(headers or {})}
        if authenticated:
            supplied["Authorization"] = "Bearer " + self.app.token
        connection.request(
            "POST" if body is not None else "GET",
            path,
            json.dumps(body) if body is not None else None,
            supplied,
        )
        response = connection.getresponse()
        result = response.status, response.read(), dict(response.getheaders())
        connection.close()
        return result

    def ticket(self):
        status, raw, _ = self.request("/api/import-download", {"id": self.batch["id"]})
        self.assertEqual(status, 200)
        return json.loads(raw)["url"]

    def test_download_ticket_is_exact_single_use_and_preserves_filename(self):
        self.assertEqual(
            self.request("/api/import-download", {"id": self.batch["id"]}, authenticated=False)[0],
            403,
        )
        self.assertEqual(
            self.request("/api/import-original/" + self.batch["id"], authenticated=False)[0], 403
        )
        url = self.ticket()
        status, raw, headers = self.request(url, authenticated=False)
        self.assertEqual(status, 200)
        self.assertEqual(raw, self.note.read_bytes())
        self.assertEqual(
            headers["Content-Disposition"],
            "attachment; filename*=UTF-8''" + quote(self.note.name, safe=""),
        )
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(self.request(url, authenticated=False)[0], 400)
        self.assertEqual(self.request(url + "/extra", authenticated=False)[0], 403)
        self.assertEqual(self.request(url, {}, authenticated=False)[0], 403)

    def test_expired_ticket_and_cross_origin_requests_are_blocked(self):
        with patch("jarvis.import_web.time.monotonic", return_value=100):
            url = self.ticket()
        with patch("jarvis.import_web.time.monotonic", return_value=160):
            self.assertEqual(self.request(url, authenticated=False)[0], 400)
        url = self.ticket()
        for headers in (
            {"Origin": "http://example.invalid"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Host": "example.invalid"},
        ):
            self.assertEqual(self.request(url, authenticated=False, headers=headers)[0], 403)
        self.assertEqual(self.request(url, authenticated=False)[0], 200)

    def test_tickets_bind_one_original_and_have_bounded_pending_count(self):
        url = self.ticket()
        other = self.root / "other.txt"
        other.write_bytes(b"Different original")
        second = self.app.imports.import_path(other)
        self.assertNotEqual(self.batch["id"], second["id"])
        self.assertEqual(
            self.request(url + "?id=" + second["id"], authenticated=False)[1],
            self.note.read_bytes(),
        )
        with patch("jarvis.import_web.time.monotonic", return_value=100):
            for _ in range(64):
                self.ticket()
            self.assertEqual(self.request("/api/import-download", {"id": self.batch["id"]})[0], 400)
        with patch("jarvis.import_web.time.monotonic", return_value=161):
            self.ticket()
        self.assertEqual(len(self.app.import_downloads), 1)
