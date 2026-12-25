"""No live inbox, models or network. Each fixture owns a temporary SQLite database."""

import errno
import fcntl
import hashlib
import os
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import test_release

from jarvis.background import BackgroundJobs
from jarvis.import_service import ImportService, InboxWatcher
from jarvis.import_staging import stage
from jarvis.inbox_organizer import InboxOrganizer


class InboxWatchReliability(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.service = ImportService(self.settings, self.db)
        self.watcher = InboxWatcher(self.service)
        self.jobs = BackgroundJobs(self.agent)
        self.watcher.paused = self.jobs.imports_paused

    def write(self, name="note.txt", payload=b"example"):
        path = self.settings.inbox / name
        path.write_bytes(payload)
        return path

    def test_restart_reserves_import_slots_for_fresh_notes(self):
        known = [self.write(f"old{i}.txt") for i in range(5)]
        for path in known:
            self.service.import_path(path)
        fresh = self.write("fresh.txt", b"newcanary")
        later = self.write("later.txt", b"latercanary")
        InboxOrganizer(self.service).set_limits(3, 1)
        ordered = [(p, p.stat()) for p in (*known, fresh, later)]
        with (
            patch.object(self.service, "eligible_paths", return_value=ordered),
            patch.object(self.service, "import_path", wraps=self.service.import_path) as ingest,
        ):
            self.watcher.poll()
            ingest.assert_not_called()
            self.watcher.poll()
            self.assertEqual([call.args[0] for call in ingest.call_args_list], [fresh])
            self.assertEqual(len(self.db.lexical_search("newcanary")), 1)
            self.assertEqual(self.db.lexical_search("latercanary"), [])
            self.watcher.poll()
            self.assertEqual([call.args[0] for call in ingest.call_args_list], [fresh, later])
            self.assertEqual(len(self.db.lexical_search("latercanary")), 1)

    def test_restart_repairs_missing_retained_file_and_detects_changes_after_first_poll(self):
        source = self.write()
        original = Path(self.service.import_path(source)["blob_path"])
        changed = self.write("edited.txt", b"before")
        self.service.import_path(changed)
        self.watcher.poll()
        original.unlink()
        changed.write_bytes(b"replacementcanary")
        self.watcher.poll()
        self.assertEqual(original.read_bytes(), b"example")
        self.assertEqual(self.db.lexical_search("replacementcanary"), [])
        self.watcher.poll()
        self.assertEqual(len(self.db.lexical_search("replacementcanary")), 1)

    def test_new_arrivals_restart_reserves_first_slot_for_real_work(self):
        organizer = InboxOrganizer(self.service)
        known = [self.write(f"old{i}.txt") for i in range(4)]
        for path in known:
            self.service.import_path(path)
        organizer.set_limits(1, 1, auto_sort=True, auto_sort_scope="new")
        fresh = self.write("fresh.txt", b"freshcanary")
        # Simulate a crash after a separate import but before the automatic move.
        # A matching receipt alone cannot mark this post-baseline path finished.
        pending = self.write("pending.txt", known[0].read_bytes())
        self.service.import_path(pending)
        ordered = [(p, p.stat()) for p in (*known, fresh, pending)]
        with (
            patch.object(self.service, "eligible_paths", return_value=ordered),
            patch.object(self.service, "import_path", wraps=self.service.import_path) as ingest,
        ):
            self.watcher.poll()
            ingest.assert_not_called()
            self.watcher.poll()
            self.assertEqual([call.args[0] for call in ingest.call_args_list], [fresh])
            self.assertEqual(len(self.db.lexical_search("freshcanary")), 1)
            self.assertTrue(pending.exists())
            self.watcher.poll()
            self.assertEqual([call.args[0] for call in ingest.call_args_list], [fresh, pending])
        self.assertEqual({m["path"] for m in organizer.history()}, {"fresh.txt", "pending.txt"})
        self.assertTrue(all(path.exists() for path in known))

    def test_new_arrivals_baseline_still_reimports_changes_and_restores_originals(self):
        missing = self.write()
        original = Path(self.service.import_path(missing)["blob_path"])
        edited = self.write("edit.txt", b"before")
        self.service.import_path(edited)
        organizer = InboxOrganizer(self.service)
        organizer.set_limits(1, 2, auto_sort=True, auto_sort_scope="new")
        original.unlink()
        edited.write_bytes(b"updatedcanary")
        self.watcher.poll()
        self.watcher.poll()
        self.assertEqual(original.read_bytes(), missing.read_bytes())
        self.assertEqual(len(self.db.lexical_search("updatedcanary")), 1)
        self.assertTrue(edited.exists())
        self.assertFalse(organizer.history())

    def test_undecodable_directory_or_filename_does_not_abort_discovery(self):
        bad_name = self.write(os.fsdecode(b"bad-\xff.txt"), b"unreadablecanary")
        folder = self.settings.inbox / os.fsdecode(b"folder-\xfe")
        folder.mkdir()
        (folder / "nested.txt").write_bytes(b"unreadablecanary")
        normal = self.write("café 🌿.txt", b"validcanary")
        self.watcher.poll()
        self.watcher.poll()
        self.assertEqual(set(self.watcher.seen), {normal})
        self.assertEqual(self.db.lexical_search("unreadablecanary"), [])
        self.assertEqual(len(self.db.lexical_search("validcanary")), 1)
        self.assertEqual(bad_name.read_bytes(), b"unreadablecanary")

    def test_idle_poll_does_not_read_sqlite_pause_state_for_each_file(self):
        for i in range(128):
            self.write(f"{i}.txt")
        self.watcher.poll()
        self.assertEqual(len(self.watcher.seen), 128)
        self.watcher.seen = {p: (sig, True) for p, (sig, _) in self.watcher.seen.items()}
        self.watcher.paused = Mock(wraps=self.jobs.imports_paused)
        with (
            patch("jarvis.import_service.time.monotonic", return_value=10),
            patch.object(self.service, "import_path") as ingest,
        ):
            self.watcher.poll()
        self.assertEqual(self.watcher.paused.call_count, 1)
        ingest.assert_not_called()

    def test_pause_while_discovering_stops_before_import(self):
        path = self.write()
        self.watcher.poll()

        def discovered(**kwargs):
            self.jobs.set_imports_paused(True)
            yield path, path.stat()

        with patch.object(self.service, "eligible_paths", discovered):
            self.watcher.poll()
        self.assertFalse(self.watcher.seen[path][1])
        self.assertEqual(self.service.store.summary()["imports"], 0)
        self.jobs.set_imports_paused(False)
        self.watcher.poll()
        self.assertTrue(self.watcher.seen[path][1])

    def test_long_walk_honors_pause_while_listing_unscheduled_files(self):
        path = self.write()
        self.watcher.paused = Mock(side_effect=[False, True])
        with patch("jarvis.import_service.time.monotonic", side_effect=[0.0, 1.0]):
            self.watcher.poll()
        self.assertNotIn(path, self.watcher.seen)
        self.assertEqual(self.watcher.paused.call_count, 2)

    def test_pause_during_skipped_entries_preserves_unvisited_state(self):
        self.check_skipped_walk(lambda: self.jobs.set_imports_paused(True))

    def test_shutdown_during_skipped_entries_preserves_unvisited_state(self):
        self.check_skipped_walk(self.watcher.stop.set)

    def check_skipped_walk(self, signal):
        path = self.write()
        self.watcher.poll()
        before = dict(self.watcher.seen)
        self.watcher.retry_after[path] = 99
        for i in range(8):
            self.write(f"fake{i}.txt")
        clock = Mock(return_value=0.0)

        def skipped(*args):
            signal()
            clock.return_value = 1.0
            return True

        with (
            patch("jarvis.import_service.ignored_image", side_effect=skipped) as skip,
            patch("jarvis.import_service.time.monotonic", clock),
        ):
            self.watcher.poll()
        self.assertEqual(skip.call_count, 1)
        self.assertEqual(self.watcher.seen, before)
        self.assertEqual(self.watcher.retry_after, {path: 99})
        self.assertEqual(self.service.store.summary()["imports"], 0)

    def test_concurrent_import_keeps_pending_path_and_can_resume_once(self):
        path = self.write()
        self.watcher.poll()
        with (self.service.root / "import.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.watcher.poll()
            self.assertFalse(self.watcher.seen[path][1])
            self.assertIn("Another import", self.watcher.error)
            self.assertEqual(self.service.store.summary()["records"], 0)
        self.watcher.retry_after[path] = 0
        self.watcher.poll()
        self.watcher.poll()
        self.assertTrue(self.watcher.seen[path][1])
        self.assertNotIn(path, self.watcher.retry_after)
        self.assertIsNone(self.watcher.error)
        self.assertEqual(self.service.store.summary()["records"], 1)

    def test_swap_after_stat_requires_two_new_stable_polls_before_import_and_sort(self):
        organizer = InboxOrganizer(self.service)
        organizer.set_limits(3, 1, auto_sort=True, auto_sort_scope="all")
        path = self.write()
        self.watcher.poll()
        discover = self.service.eligible_paths

        def swapped(**kwargs):
            for source, info in discover(**kwargs):
                replacement = self.root / "replacement.txt"
                replacement.write_text("changed")
                replacement.replace(source)
                yield source, info

        with patch.object(self.service, "eligible_paths", swapped):
            self.watcher.poll()
        self.assertEqual(path.read_text(), "changed")
        self.assertFalse(organizer.history())
        self.assertIsNone(self.watcher.error)
        self.assertNotIn(path, self.watcher.retry_after)
        self.watcher.poll()
        self.assertEqual(self.service.store.summary()["records"], 0)
        self.watcher.poll()
        self.assertFalse(path.exists())
        self.assertEqual(len(organizer.history()), 1)
        self.assertEqual(len(self.db.lexical_search("changed")), 1)
        self.assertEqual(self.db.lexical_search("example"), [])

    def test_in_place_write_after_open_defers_preservation(self):
        path = self.write()
        self.watcher.poll()

        def still_downloading(*args):
            path.write_text("updated content")

        with patch("jarvis.import_service.check_image", still_downloading):
            self.watcher.poll()
        self.assertNotIn(path, self.watcher.seen)
        self.assertEqual(list(self.service.originals.iterdir()), [])
        self.assertIsNone(self.watcher.error)
        self.watcher.poll()
        self.assertEqual(self.service.store.summary()["imports"], 0)
        self.watcher.poll()
        self.assertEqual(len(self.db.lexical_search("updated")), 1)

    def test_pause_during_import_defers_automatic_move(self):
        self.check_move_deferred(lambda: self.jobs.set_imports_paused(True))

    def test_shutdown_during_import_defers_automatic_move(self):
        self.check_move_deferred(self.watcher.stop.set)

    def test_shutdown_during_preview_defers_automatic_move(self):
        self.check_move_deferred(self.watcher.stop.set, "preview")

    def test_pause_after_full_move_hash_defers_before_journal(self):
        self.check_move_deferred(lambda: self.jobs.set_imports_paused(True), "_snapshot")

    def test_identical_replacement_before_move_must_stabilize_again(self):
        def swap():
            replacement = self.root / "replacement.txt"
            replacement.write_text("example")
            replacement.replace(self.settings.inbox / "note.txt")

        self.check_move_deferred(swap, "preview", changed=True)

    def check_move_deferred(self, signal, stage="import_path", changed=False):
        organizer = InboxOrganizer(self.service)
        organizer.set_limits(3, 1, auto_sort=True, auto_sort_scope="all")
        owner = self.service if stage == "import_path" else InboxOrganizer
        original = getattr(owner, stage)
        path = self.write()
        self.watcher.poll()

        def interrupt(*args, **kwargs):
            result = original(*args, **kwargs)
            if stage != "_snapshot" or not kwargs.get("reuse_receipt"):
                signal()
            return result

        with patch.object(owner, stage, interrupt):
            self.watcher.poll()
        self.assertTrue(path.is_file())
        self.assertFalse(organizer.history())
        self.assertIsNone(self.watcher.error)
        if changed:
            self.watcher.poll()
        self.assertFalse(self.watcher.seen[path][1])
        self.jobs.set_imports_paused(False)
        self.watcher.stop.clear()
        self.watcher.poll()
        self.assertFalse(path.exists())
        self.assertEqual((path.parent / "Sorted/documents" / path.name).read_bytes(), b"example")
        self.assertEqual(len(organizer.history()), 1)
        self.assertEqual(self.service.store.summary()["records"], 1)

    def test_replacement_after_fresh_copy_is_not_published(self):
        self.check_replaced_original()

    def test_replacement_after_duplicate_verification_is_not_published_on_cli_retry(self):
        self.check_replaced_original(retry=True)

    def test_replacement_after_orphan_verification_is_not_published(self):
        self.check_replaced_original(orphan=True)

    def check_replaced_original(self, *, retry=False, orphan=False):
        source = self.write()
        if retry:
            self.service.import_path(source)
        if orphan:
            key = hashlib.sha256(source.read_bytes()).hexdigest()
            (self.service.originals / key).write_bytes(source.read_bytes())
        preserve = self.service.preserve

        def swap(*args, **kwargs):
            result = preserve(*args, **kwargs)
            replacement = self.root / "replacement.txt"
            replacement.write_text("changed")
            replacement.replace(result[1])
            return result

        with (
            patch.object(self.service, "preserve", swap),
            patch("jarvis.import_service.stage") as parser,
        ):
            result = self.service.import_path(source, retry=retry)
        parser.assert_not_called()
        self.assertEqual(result["status"], "error")
        self.assertIn("inconsistent", result["report"]["error"])
        self.assertEqual(self.service.store.summary()["records"], int(retry))
        self.assertEqual(self.db.lexical_search("changed"), [])
        self.assertEqual(source.read_bytes(), b"example")

    def test_retry_and_duplicate_reject_changed_retained_original(self):
        source = self.write()
        batch = self.service.import_path(source)
        stored = Path(batch["blob_path"])
        before = self.service.store.summary()
        stored.chmod(0o600)
        stored.write_bytes(b"changed")  # Same size as "example".
        copied = self.write("copy.txt")
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.service.import_path(copied)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.service.retry(batch["id"])
        self.assertEqual(self.service.store.summary(), before)
        self.assertEqual(self.service.store.batch(batch["id"]), batch)
        self.assertEqual(self.db.lexical_search("changed"), [])
        self.assertEqual(self.service.progress, {})
        self.assertEqual(source.read_bytes(), b"example")

    def test_replaced_retained_copy_same_size_cannot_pass_an_unchanged_receipt(self):
        source = self.write()
        batch = self.service.import_path(source)
        stored = Path(batch["blob_path"])
        swapped = self.root / "replacement"
        swapped.write_bytes(b"changed")
        swapped.chmod(0o400)
        swapped.replace(stored)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.service.import_path(source)
        self.watcher.poll()
        self.watcher.poll()
        self.assertIn("inconsistent", self.watcher.error)
        self.assertFalse(self.watcher.seen[source][1])
        self.assertEqual(self.service.store.batch(batch["id"]), batch)
        self.assertEqual(self.service.progress, {})
        self.assertEqual(stored.read_bytes(), b"changed")
        self.assertEqual(source.read_bytes(), b"example")
        self.assertEqual(self.db.lexical_search("changed"), [])

    def test_restored_retained_copy_is_hashed_only_once(self):
        source = self.write()
        batch = self.service.import_path(source)
        stored = Path(batch["blob_path"])
        swapped = self.root / "replacement"
        swapped.write_bytes(source.read_bytes())
        swapped.chmod(0o400)
        swapped.replace(stored)
        with patch.object(self.service, "_hash_stream", wraps=self.service._hash_stream) as read:
            self.assertTrue(self.service.import_path(source)["duplicate"])
            self.assertEqual(read.call_count, 1)
            self.assertTrue(self.service.import_path(source)["duplicate"])
            self.assertEqual(read.call_count, 1)
        with patch.object(self.service, "import_path", side_effect=AssertionError("rechecked")):
            self.watcher.poll()
            self.watcher.poll()
        self.assertTrue(self.watcher.seen[source][1])
        self.assertFalse(self.watcher.error)
        self.assertEqual(self.service.store.summary()["records"], 1)

    def test_legacy_retained_copy_keeps_no_hash_restart_and_no_backfill(self):
        source = self.write()
        self.service.import_path(source)
        with self.db.connect() as c:
            c.execute("UPDATE imports SET report=json_remove(report,'$.retained_fingerprint')")
        with patch.object(self.service, "_hash_stream", side_effect=AssertionError("rehash")):
            self.assertNotIn("retained_fingerprint", self.service.import_path(source)["report"])
            self.watcher.poll()
            self.watcher.poll()
        self.assertTrue(self.watcher.seen[source][1])
        self.assertFalse(self.watcher.error)

    def test_replacement_during_retry_never_publishes_the_staged_rows(self):
        batch = self.service.import_path(self.write())

        read_by_parser = []

        def changed(original, *args, **kwargs):
            replacement = self.root / "replacement.txt"
            replacement.write_text("changed")
            replacement.replace(Path(batch["blob_path"]))
            read_by_parser.append(original.read_bytes())
            return stage(original, *args, **kwargs)

        with patch("jarvis.import_service.stage", changed):
            retry = self.service.retry(batch["id"])
        self.assertEqual(retry["status"], "error")
        self.assertIn("changed during", retry["report"]["error"])
        self.assertEqual(read_by_parser, [b"example"])
        self.assertEqual(self.service.store.summary()["records"], 1)
        self.assertEqual(self.db.lexical_search("changed"), [])
        self.assertEqual(self.service.progress, {})

    def test_cancellation_interrupts_verification_before_reindexing(self):
        batch = self.service.import_path(self.write("notes.dat", bytes(2 * 1024**2)))
        self.assertEqual(Path(batch["blob_path"]).stat().st_mode & 0o777, 0o400)

        def cancel_midstream():
            if progress := self.service.progress:
                self.assertEqual(progress["bytes"], 1024**2)
                return True
            return False

        with (
            patch.object(self.service.cancel, "is_set", cancel_midstream),
            self.assertRaises(InterruptedError),
        ):
            self.service.retry(batch["id"])
        self.assertEqual(self.service.store.batch(batch["id"]), batch)
        self.assertEqual(self.service.progress, {})
        self.assertEqual(self.service.retry(batch["id"])["status"], "complete")

    def test_cancel_duplicate_check_keeps_only_the_existing_receipt(self):
        first = self.write()
        self.service.import_path(first)
        duplicate = self.write("copy.txt")
        self.service.cancel.set()
        with self.assertRaises(InterruptedError):
            self.service.import_path(duplicate)
        with self.db.connect() as c:
            rows = c.execute("SELECT path FROM import_inputs").fetchall()
        self.assertEqual([r[0] for r in rows], [str(first)])
        self.assertEqual(self.service.progress, {})
        self.assertEqual(duplicate.read_bytes(), first.read_bytes())
        self.assertEqual(len(list(self.service.originals.iterdir())), 1)

    def test_failed_tempfile_creation_preserves_the_storage_error(self):
        path = self.write()
        with (
            patch(
                "jarvis.import_service.tempfile.NamedTemporaryFile",
                side_effect=OSError(errno.ENOSPC, "out of space"),
            ),
            self.assertRaises(OSError) as error,
        ):
            self.service.import_path(path)
        self.assertEqual(error.exception.errno, errno.ENOSPC)
        self.assertEqual(path.read_bytes(), b"example")
        self.assertEqual(self.service.progress, {})

    def test_failed_copy_clears_progress_and_removes_partial_file(self):
        path = self.write()
        with (
            patch.object(os, "fsync", side_effect=OSError("write failed")),
            self.assertRaisesRegex(OSError, "write failed"),
        ):
            self.service.import_path(path)
        self.assertEqual(self.service.progress, {})
        self.assertEqual(list(self.service.originals.iterdir()), [])
        self.assertEqual(self.service.store.summary()["imports"], 0)
        self.assertEqual(path.read_bytes(), b"example")
        self.assertEqual(self.service.import_path(path)["status"], "complete")

    def test_duplicate_receipt_checks_retained_file_without_rehashing(self):
        source = self.write()
        first = self.service.import_path(source)
        stored = Path(first["blob_path"])
        with patch.object(self.service, "_hash_stream", side_effect=AssertionError("rehash")):
            self.assertTrue(self.service.import_path(source)["duplicate"])
            stored.chmod(0o600)
            stored.write_bytes(b"short")
            with self.assertRaisesRegex(ValueError, "inconsistent"):
                self.service.import_path(source)
            stored.unlink()
            stored.symlink_to(source)
            with self.assertRaises(PermissionError):
                self.service.import_path(source)
        # A missing retained copy can still be restored from its intact source.
        stored.unlink()
        self.assertTrue(self.service.import_path(source)["duplicate"])
        self.assertEqual(stored.read_bytes(), b"example")
        self.assertEqual(self.service.store.summary()["records"], 1)

    def test_input_replaced_during_duplicate_lookup_must_stabilize_again(self):
        source = self.write()
        batch = self.service.import_path(source)
        organizer = InboxOrganizer(self.service)
        organizer.set_limits(1, 1, auto_sort=True, auto_sort_scope="all")
        self.watcher.poll()
        read = self.service.store.batch

        def swap(*args):
            result = read(*args)
            alternate = self.root / "incoming.txt"
            alternate.write_bytes(b"revised")
            alternate.replace(source)
            return result

        with (
            patch.object(self.service.store, "batch", swap),
            patch.object(self.service, "_hash_stream", side_effect=AssertionError("rehash")),
        ):
            self.watcher.poll()
        self.assertIsNone(self.watcher.error)
        self.assertNotIn(source, self.watcher.seen)
        self.assertFalse(organizer.history())
        self.assertEqual(Path(batch["blob_path"]).read_bytes(), b"example")
        self.watcher.poll()
        self.assertEqual(self.db.lexical_search("revised"), [])
        self.watcher.poll()
        self.assertEqual(len(self.db.lexical_search("revised")), 1)
        self.assertEqual(len(organizer.history()), 1)

    def test_first_import_reports_input_changed_before_receipt(self):
        source = self.write()
        before = hashlib.sha256(source.read_bytes()).hexdigest()
        process = self.service._process

        def swap(*args, **kwargs):
            result = process(*args, **kwargs)
            alternate = self.root / "incoming.txt"
            alternate.write_bytes(b"revised")
            alternate.replace(source)
            return result

        organizer = InboxOrganizer(self.service)
        with (
            patch.object(self.service, "_process", swap),
            self.assertRaisesRegex(ValueError, "changed"),
        ):
            organizer.ingest("note.txt", before)
        self.assertFalse(organizer.manifest()["items"])
        self.assertEqual((self.service.originals / before).read_bytes(), b"example")
        self.assertEqual(source.read_bytes(), b"revised")
        self.assertFalse(organizer.preview("note.txt")["duplicate"])
        self.watcher.poll()
        self.watcher.poll()
        self.assertEqual(len(self.db.lexical_search("revised")), 1)

    def test_renamed_parent_invalidates_duplicate_even_with_unchanged_descriptor(self):
        directory = self.settings.inbox / "incoming"
        directory.mkdir()
        source = self.write("incoming/archive.txt")
        digest = self.service.import_path(source)["id"]
        read = self.service.store.batch
        previous = self.root / "previous-directory"

        def swap(*args):
            result = read(*args)
            directory.rename(previous)
            directory.mkdir()
            source.write_bytes(b"revised")
            return result

        with (
            patch.object(self.service.store, "batch", swap),
            self.assertRaisesRegex(ValueError, "changed"),
        ):
            self.service.import_path(source, expected_sha256=digest)
        self.assertEqual((previous / "archive.txt").read_bytes(), b"example")
        self.assertEqual(source.read_bytes(), b"revised")
        self.assertNotEqual(self.service.import_path(source)["id"], digest)

    def test_retry_verifies_zip_container_without_opening_excluded_members(self):
        source = self.settings.inbox / "synthetic.zip"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("public/note.txt", "visible")
            archive.writestr("hidden/note.json", '{"data":"privatefixture"}')
        with self.db.connect() as c:
            c.execute(
                """INSERT INTO app_settings VALUES ('private_archive_prefixes','["hidden/"]')"""
            )
        read = zipfile.ZipFile.open
        opened = []

        def track(archive, name, *args, **kwargs):
            opened.append(name.filename if isinstance(name, zipfile.ZipInfo) else name)
            return read(archive, name, *args, **kwargs)

        with patch.object(zipfile.ZipFile, "open", track):
            first = self.service.import_path(source)
            retry = self.service.retry(first["id"])
        self.assertEqual(opened, ["public/note.txt", "public/note.txt"])
        self.assertEqual(retry["report"]["ignored_private"], 1)
        self.assertEqual(retry["report"]["file_metadata"]["sample_members"], ["public/note.txt"])
        self.assertEqual(retry["report"]["new_records"], 0)
        self.assertEqual(retry["status"], "complete")
        self.assertEqual(self.db.lexical_search("privatefixture"), [])
