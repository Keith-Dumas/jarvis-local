"""Synthetic recovery rehearsals; never operate on the user's library."""

import fcntl
import hashlib
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_release

from jarvis.background import BackgroundJobs
from jarvis.database import Database
from jarvis.health import snapshot
from jarvis.import_service import ImportService
from jarvis.library_backup import restore_library
from jarvis.operations import RecoveryService
from jarvis.streaming import Cancelled
from jarvis.web import LocalServer, WebApp


class RecoveryOperationsTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.imports = ImportService(self.settings, self.db)
        note = self.root / "source.txt"
        note.write_text("Portable Cedar recovery evidence")
        self.batch = self.imports.import_path(note)
        self.jobs = BackgroundJobs(self.agent)
        self.recovery = RecoveryService(self.settings, self.db)

    def job(self, ident):
        return next(job for job in self.jobs.list() if job["id"] == ident)

    def enqueue(self, mode="database"):
        return self.jobs.enqueue("backup", {"mode": mode})

    def test_plan_is_read_only_and_exact_about_originals(self):
        before = self.db.path.read_bytes()
        state = self.recovery.snapshot()
        self.assertFalse(self.recovery.root.exists())
        database, library = state["modes"]
        self.assertFalse(database["originals_included"])
        self.assertEqual(database["originals_bytes"], 0)
        self.assertTrue(library["originals_included"])
        self.assertGreater(library["required_bytes"], database["required_bytes"])
        self.assertFalse(state["restore"]["available_in_ui"])
        self.assertEqual(state["restore"]["policy"], "new_directory_only")
        self.assertEqual(before, self.db.path.read_bytes())

    def test_strict_backup_scope_and_duplicate_pending_rejected(self):
        for scope in ({}, {"mode": []}, {"mode": "all"}, {"mode": "database", "path": "/tmp"}):
            with self.assertRaises(ValueError):
                self.jobs.enqueue("backup", scope)
        with self.assertRaises(ValueError):
            self.jobs.enqueue("backup", {"mode": "database"}, {"limit": 1})
        self.enqueue()
        with self.assertRaisesRegex(ValueError, "already pending"):
            self.enqueue("library")

    def test_retry_obeys_backup_ownership_without_counting_itself_on_resume(self):
        failed = self.enqueue()
        with self.db.connect() as connection:
            connection.execute("UPDATE background_jobs SET status='error' WHERE id=?", (failed,))
        pending = self.enqueue("library")
        with self.assertRaisesRegex(ValueError, "already pending"):
            self.jobs.control(failed, "retry")
        self.assertEqual(self.job(failed)["status"], "error")
        self.jobs.control(pending, "cancel")
        self.jobs.control(failed, "retry")
        self.jobs.control(failed, "pause")
        self.jobs.control(failed, "resume")
        self.assertEqual(self.job(failed)["status"], "queued")

    def test_retry_cannot_bypass_pending_queue_limit(self):
        failed = self.enqueue()
        with self.db.connect() as connection:
            connection.execute("UPDATE background_jobs SET status='error' WHERE id=?", (failed,))
        pending = [self.jobs.enqueue("embed", {"query": "Cedar"}) for _ in range(20)]
        with self.assertRaisesRegex(ValueError, "maximum 20"):
            self.jobs.control(failed, "retry")
        self.assertEqual(self.job(failed)["status"], "error")
        self.jobs.control(pending[0], "cancel")
        self.jobs.control(failed, "retry")
        self.assertEqual(self.job(failed)["status"], "queued")

    def test_low_storage_fails_before_creating_destination(self):
        ident = self.enqueue()
        with patch("jarvis.operations.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            self.assertFalse(self.recovery.plan("database")["can_start"])
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "error")
        self.assertIn("storage", self.job(ident)["error"])
        self.assertFalse(self.recovery.root.exists())

    def test_database_checkpoint_is_verified_and_does_not_include_originals(self):
        ident = self.enqueue()
        self.jobs.step(self.job(ident))
        job = self.job(ident)
        self.assertEqual(job["status"], "complete")
        self.assertTrue(job["progress"]["verified"])
        artifact = self.recovery.snapshot()["backups"][0]
        self.assertEqual(artifact["verification"], "verified_at_creation")
        directory = self.recovery.root / f"database-{ident}"
        self.assertFalse((directory / "originals").exists())
        manifest = json.loads((directory / "manifest.json").read_text())
        self.assertEqual(
            manifest["database_sha256"],
            hashlib.sha256((directory / "jarvis.sqlite3").read_bytes()).hexdigest(),
        )
        restored = Database.restore(directory / "jarvis.sqlite3", self.root / "new-checkpoint")
        with Database(restored).connect() as c:
            self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])
            row = c.execute(
                "SELECT status,error FROM background_jobs WHERE id=?", (ident,)
            ).fetchone()
            self.assertEqual(row["status"], "paused")
            self.assertIn("Interrupted by restore", row["error"])

    def test_portable_fixture_restores_originals_search_and_new_paths(self):
        ident = self.enqueue("library")
        self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "complete")
        directory = self.recovery.root / f"library-{ident}"
        target = self.root / "new-portable"
        restored = Database(restore_library(directory, target))
        with restored.connect() as c:
            record = c.execute("SELECT id,blob_path FROM imports").fetchone()
            self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(record["id"], self.batch["id"])
        self.assertEqual(record["blob_path"], str(target / "imports/originals" / self.batch["id"]))
        self.assertEqual(
            hashlib.sha256((target / "imports/originals" / record["id"]).read_bytes()).hexdigest(),
            record["id"],
        )
        self.assertTrue(restored.lexical_search("Cedar"))
        self.assertEqual(len(list((target / "imports/organized").rglob("*.md"))), 1)
        with self.assertRaises(ValueError):
            restore_library(directory, self.settings.home)
        with self.assertRaises(FileExistsError):
            Database.restore(directory / "jarvis.sqlite3", target)

    def test_cancel_copy_removes_partial_and_never_publishes_manifest(self):
        ident = self.enqueue()
        backup = self.db.backup

        def interrupted(target, **options):
            self.jobs.control(ident, "cancel")
            return backup(target, **options)

        with patch.object(self.db, "backup", side_effect=interrupted):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "cancelled")
        self.assertEqual(self.recovery.snapshot()["backups"], [])
        self.assertEqual(list(self.recovery.root.iterdir()), [])
        self.assertFalse(self.job(ident)["progress"]["verified"])

    def test_database_page_callback_can_cancel_and_removes_target(self):
        cancel, events = threading.Event(), []

        def progress(**event):
            events.append(event)
            cancel.set()

        target = self.root / "cancelled.sqlite3"
        with self.assertRaises(Cancelled):
            self.db.backup(target, cancel=cancel, progress=progress)
        self.assertTrue(events)
        self.assertFalse(target.exists())

    def test_pause_during_original_chunk_cleans_copy_and_resumes_from_new_stage(self):
        ident = self.enqueue("library")
        old_progress = self.jobs.progress

        def progress(job, **changes):
            old_progress(job, **changes)
            if changes.get("phase") == "originals":
                self.jobs.control(ident, "pause")

        with patch.object(self.jobs, "progress", side_effect=progress):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "paused")
        self.assertEqual(self.recovery.snapshot()["backups"], [])
        self.assertEqual(list(self.recovery.root.iterdir()), [])
        self.jobs = BackgroundJobs(self.agent)
        self.jobs.control(ident, "resume")
        self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "complete")

    def test_storage_drops_during_copy_and_timeout_leave_no_verified_artifact(self):
        ident = self.enqueue()
        space = [SimpleNamespace(free=1024**4), SimpleNamespace(free=0)]
        with patch("jarvis.operations.shutil.disk_usage", side_effect=space):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "error")
        self.assertIn("storage", self.job(ident)["error"])
        self.assertEqual(self.recovery.snapshot()["backups"], [])
        target = self.root / "timeout.sqlite3"
        with self.assertRaisesRegex(ValueError, "limit"):
            self.db.backup(target, timeout=-1)
        self.assertFalse(target.exists())

    def test_interrupted_publication_is_unverified_and_never_overwrites(self):
        ident = self.enqueue()
        rename = Path.rename

        def fail_manifest(path, target):
            if path.name == "manifest.json":
                raise OSError("fixture publication failure")
            return rename(path, target)

        with patch.object(Path, "rename", fail_manifest):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "error")
        state = self.recovery.snapshot()
        self.assertEqual(state["backups"], [])
        self.assertEqual(len(state["incomplete_backups"]), 1)
        directory = self.recovery.root / f"database-{ident}"
        marker = directory / "preserve.txt"
        marker.write_text("preserve")
        self.jobs.control(ident, "retry")
        self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "error")
        self.assertIn("preserved", self.job(ident)["error"])
        self.assertEqual(marker.read_text(), "preserve")

    def test_failure_and_retry_clean_only_owned_partial(self):
        ident = self.enqueue("library")
        other = self.recovery.root / ".partial-database-unrelated"
        other.mkdir(parents=True)
        (other / "keep.txt").write_text("keep")
        with patch(
            "jarvis.library_backup.copy_original", side_effect=OSError("fixture disk error")
        ):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "error")
        self.assertEqual(self.recovery.snapshot()["backups"], [])
        self.assertTrue((other / "keep.txt").exists())
        self.assertNotIn("fixture disk error", self.job(ident)["error"])
        self.jobs.control(ident, "retry")
        self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "complete")
        self.assertTrue((other / "keep.txt").exists())

    def test_restart_pauses_abandoned_jobs_and_preserves_completed_history(self):
        ident = self.enqueue()
        conversation = self.db.create_conversation("Preserve")
        turn = self.db.start_turn(conversation, {}, [])
        self.db.add_message(conversation, "assistant", "Saved partial output", turn_id=turn)
        complete = self.db.start_turn(conversation, {}, [])
        self.db.finish_turn(complete, "complete")
        with self.db.connect() as c:
            c.execute("UPDATE background_jobs SET status='running' WHERE id=?", (ident,))
            before = [tuple(r) for r in c.execute("SELECT * FROM turns ORDER BY id")]
            messages = [tuple(r) for r in c.execute("SELECT * FROM messages ORDER BY id")]
        self.jobs.stop_event.set()
        self.jobs._run()
        job = self.job(ident)
        self.assertEqual(job["status"], "paused")
        self.assertIn("Interrupted", job["error"])
        health = snapshot(SimpleNamespace(background=self.jobs))
        self.assertEqual(health["recovery"]["orphan_chat_candidates"], 1)
        with self.db.connect() as c:
            self.assertEqual(
                before, [tuple(r) for r in c.execute("SELECT * FROM turns ORDER BY id")]
            )
            self.assertEqual(
                messages, [tuple(r) for r in c.execute("SELECT * FROM messages ORDER BY id")]
            )
        self.jobs.control(ident, "resume")
        self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "complete")

    def test_external_worker_owns_reconciliation_and_chat_lock_owns_candidates(self):
        ident = self.enqueue()
        conversation = self.db.create_conversation("External")
        self.db.start_turn(conversation, {}, [])
        with self.db.connect() as c:
            c.execute("UPDATE background_jobs SET status='running' WHERE id=?", (ident,))
        with open(str(self.db.path) + ".background.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.jobs._run()
        self.assertEqual(self.job(ident)["status"], "running")
        self.assertIn("Another JARVIS process", self.jobs.error)
        with open(str(self.db.path) + ".agent.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            health = snapshot(SimpleNamespace(background=self.jobs))
        self.assertEqual(health["recovery"]["chat_owner"], "external_or_busy")
        self.assertEqual(health["recovery"]["orphan_chat_candidates"], 0)

    def test_malformed_and_symlink_backups_are_not_listed_or_restored(self):
        ident = self.enqueue("library")
        self.jobs.step(self.job(ident))
        directory = self.recovery.root / f"library-{ident}"
        manifest = directory / "manifest.json"
        original = manifest.read_bytes()
        manifest.write_text("[]")
        self.assertEqual(self.recovery.snapshot()["backups"], [])
        with self.assertRaises(ValueError):
            restore_library(directory, self.root / "bad-list")
        manifest.unlink()
        saved = self.root / "saved-manifest.json"
        saved.write_bytes(original)
        manifest.symlink_to(saved)
        self.assertEqual(self.recovery.snapshot()["backups"], [])
        with self.assertRaises((OSError, ValueError)):
            restore_library(directory, self.root / "bad-link")
        alias = self.root / "backup-alias"
        alias.symlink_to(directory)
        with self.assertRaises(ValueError):
            restore_library(alias, self.root / "bad-root")

    def test_redirected_backup_root_is_unavailable_and_never_written(self):
        target = self.root / "elsewhere"
        target.mkdir()
        self.recovery.root.symlink_to(target)
        state = self.recovery.snapshot()
        self.assertTrue(all(not mode["can_start"] for mode in state["modes"]))
        ident = self.enqueue()
        self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "error")
        self.assertEqual(list(target.iterdir()), [])

    def test_database_restore_rejects_symlink_file_and_existing_directory(self):
        source = self.db.backup(self.root / "source.sqlite3")
        alias = self.root / "alias.sqlite3"
        alias.symlink_to(source)
        with self.assertRaises(ValueError):
            Database.restore(alias, self.root / "bad-db")
        existing = self.root / "existing"
        existing.mkdir()
        marker = existing / "valuable.txt"
        marker.write_text("preserve")
        with self.assertRaises(FileExistsError):
            Database.restore(source, existing)
        self.assertEqual(marker.read_text(), "preserve")
        with patch("jarvis.database.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            with self.assertRaisesRegex(ValueError, "storage"):
                Database.restore(source, self.root / "no-space")
        self.assertFalse((self.root / "no-space").exists())

    def test_portable_restore_rejects_special_database_before_sqlite_opens_it(self):
        directory = self.root / "pipe-backup"
        directory.mkdir()
        os.mkfifo(directory / "jarvis.sqlite3")
        target = self.root / "pipe-restore"
        with patch("jarvis.library_backup.sqlite3.connect") as connect:
            with self.assertRaisesRegex(ValueError, "Invalid original file"):
                restore_library(directory, target)
        connect.assert_not_called()
        self.assertFalse(target.exists())

    def test_restore_pauses_only_unowned_jobs_in_copy_and_preserves_all_chat_history(self):
        statuses = ("queued", "running", "paused", "complete", "error", "cancelled")
        identifiers = [self.jobs.enqueue("embed", {"query": "Cedar"}) for _ in statuses]
        conversation = self.db.create_conversation("Restored history")
        for status in ("running", "complete", "cancelled", "error"):
            turn = self.db.start_turn(conversation, {"model": "fixture"}, [])
            self.db.add_message(conversation, "assistant", "Retained " + status, turn_id=turn)
            if status != "running":
                self.db.finish_turn(turn, status)
        with self.db.connect() as connection:
            for ident, status in zip(identifiers, statuses, strict=True):
                connection.execute(
                    "UPDATE background_jobs SET status=? WHERE id=?", (status, ident)
                )
            original_jobs = [
                tuple(row)
                for row in connection.execute("SELECT * FROM background_jobs ORDER BY id")
            ]
            original_history = {
                table: [
                    tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY id")
                ]
                for table in ("conversations", "turns", "messages", "audit_log")
            }
        backup = self.db.backup(self.root / "history.sqlite3")
        restored = Database(Database.restore(backup, self.root / "history-restored"))
        with restored.connect() as connection:
            for ident, status in zip(identifiers, statuses, strict=True):
                actual = connection.execute(
                    "SELECT status,error FROM background_jobs WHERE id=?", (ident,)
                ).fetchone()
                self.assertEqual(
                    actual["status"], "paused" if status in {"queued", "running"} else status
                )
                if status in {"queued", "running"}:
                    self.assertIn("Interrupted by restore", actual["error"])
            for table, rows in original_history.items():
                self.assertEqual(
                    rows,
                    [
                        tuple(row)
                        for row in connection.execute(f"SELECT * FROM {table} ORDER BY id")
                    ],
                )
        with self.db.connect() as connection:
            self.assertEqual(
                original_jobs,
                [
                    tuple(row)
                    for row in connection.execute("SELECT * FROM background_jobs ORDER BY id")
                ],
            )

    def test_portable_database_checksum_rejects_valid_database_modification(self):
        ident = self.enqueue("library")
        self.jobs.step(self.job(ident))
        directory = self.recovery.root / f"library-{ident}"
        with Database(directory / "jarvis.sqlite3").connect() as c:
            c.execute("INSERT INTO app_settings VALUES('tampered','true')")
        with self.assertRaisesRegex(ValueError, "checksum"):
            restore_library(directory, self.root / "tampered-restore")
        self.assertFalse((self.root / "tampered-restore").exists())

    def test_snapshot_progress_does_not_restart_sqlite_copy_forever(self):
        calls = []

        def progress(**event):
            calls.append(event)
            with self.db.connect() as c:
                c.execute(
                    "INSERT OR REPLACE INTO app_settings VALUES('backup_fixture',?)",
                    (str(len(calls)),),
                )

        target = self.db.backup(self.root / "stable.sqlite3", progress=progress)
        self.assertTrue(target.exists())
        self.assertLess(len(calls), 20)


class RecoveryWebTests(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        super().setUp()
        self.app = WebApp(self.agent, "recovery-test-token-" * 3)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        super().tearDown()

    def test_backup_endpoint_rejects_unauthenticated_cross_origin_and_arbitrary_paths(self):
        path, body = "/api/recovery/backup", {"mode": "database"}
        for headers in (
            {"Authorization": ""},
            {"Origin": "https://example.invalid"},
            {"Host": "example.invalid"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            self.assertEqual(self.request(path, body, headers=headers)[0], 403)
        for invalid in (
            {},
            {"mode": []},
            {"mode": "invalid"},
            {"mode": "database", "destination": str(self.workspace)},
        ):
            self.assertEqual(self.request(path, invalid)[0], 400)
        self.assertEqual(self.request(path + "?mode=library", body)[0], 400)
        self.assertEqual(self.app.background.list(), [])
        self.assertFalse((self.settings.home / "backups").exists())

    def test_backup_post_queues_only_explicit_work_and_observation_remains_read_only(self):
        status, raw, _ = self.request("/api/recovery/state")
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(raw)["restore"]["available_in_ui"])
        self.assertEqual(self.app.background.list(), [])
        status, raw, _ = self.request("/api/recovery/backup", {"mode": "database"})
        self.assertEqual(status, 202)
        ident = json.loads(raw)["id"]
        queued = self.app.background.list()
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["id"], ident)
        self.assertEqual(queued[0]["status"], "queued")
        self.assertEqual(queued[0]["scope"], {"mode": "database"})
        self.assertEqual(self.request("/api/recovery/backup", {"mode": "library"})[0], 400)
        for _ in range(2):
            self.assertEqual(self.request("/api/recovery/state")[0], 200)
        self.assertEqual(self.app.background.list(), queued)
        self.assertFalse((self.settings.home / "backups").exists())
        self.assertEqual(self.provider.received, [])
        self.assertEqual(self.provider.embedding_calls, 0)
