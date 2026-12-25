"""Exercise the actual organizer, watcher and tool boundary on a disposable library."""

import fcntl
import io
import json
import os
import tarfile
import zipfile
from unittest.mock import patch

import test_release

from jarvis.agent import JarvisAgent
from jarvis.archive_coverage import inventory
from jarvis.import_service import ImportService, InboxWatcher
from jarvis.inbox_batch import PLAN, InboxBatch
from jarvis.inbox_organizer import InboxOrganizer, no_replace
from jarvis.tools import ToolExecutor


class OrganizerTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.service = ImportService(self.settings, self.db)
        self.org = InboxOrganizer(self.service)
        self.inbox = self.settings.inbox

    def write(self, name, data):
        p = self.inbox / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def test_discovery_scope_pagination_and_dry_run(self):
        self.write("one.txt", b"sample")
        self.write("nested/two", b"another")
        self.write(".hidden", b"private")
        self.write("partial.download", b"pending")
        outside = self.root / "outside"
        outside.write_text("private")
        (self.inbox / "alias").symlink_to(outside)
        os.link(outside, self.inbox / "shared")
        a = self.org.discover(limit=1)
        b = self.org.discover(limit=1, offset=1)
        self.assertTrue(a["has_more"])
        self.assertEqual({r["path"] for r in a["items"] + b["items"]}, {"one.txt", "nested"})
        self.assertEqual(self.org.discover("nested")["items"][0]["path"], "nested/two")
        self.assertEqual(self.org.preview("one.txt")["destination"], "Sorted/documents/one.txt")
        self.assertFalse((self.inbox / "Sorted").exists())
        self.assertEqual(self.org.history(), [])
        self.assertEqual(self.org.manifest()["items"], [])
        for path in (
            "../outside",
            str(outside),
            "alias",
            "shared",
            ".hidden",
            "partial.download",
            "nested",
        ):
            with self.subTest(path=path), self.assertRaises((ValueError, OSError)):
                self.org.preview(path)

    def test_manifest_duplicate_relocation_and_undo(self):
        path = self.write("incoming/note", b"Durable local evidence.")
        peek = self.org.preview("incoming/note")
        digest = peek["sha256"]
        self.assertFalse(peek["in_manifest"])
        self.assertEqual(self.org.ingest("incoming/note", digest)["records"], 1)
        self.assertTrue(self.org.preview("incoming/note")["in_manifest"])
        self.write("copy", path.read_bytes())
        with patch(
            "jarvis.import_service.tempfile.NamedTemporaryFile",
            side_effect=AssertionError("duplicate copy"),
        ):
            copied = self.org.ingest("copy", digest)
        self.assertTrue(copied["duplicate"])
        self.assertEqual(self.org.manifest("documents", limit=1)["has_more"], True)
        self.assertEqual(len(self.org.manifest(digest)["items"]), 2)
        self.assertEqual(self.org.manifest("quasar")["items"], [])
        external = self.root / "private.txt"
        external.write_text("local CLI input")
        self.service.import_path(external)
        self.assertEqual(self.org.manifest("private")["items"], [])
        moved = self.org.move("incoming/note", digest)
        self.assertEqual(self.org.move("incoming/note", digest), moved)
        self.assertFalse(path.exists())
        self.assertTrue(self.org.preview(moved["destination"])["in_manifest"])
        self.assertEqual(self.org.manifest("incoming")["items"], [])
        self.assertEqual(self.org.history()[0], moved)
        self.assertEqual(self.org.undo(moved["id"])["state"], "undone")
        self.assertTrue(path.exists())
        self.assertTrue(self.org.preview("incoming/note")["in_manifest"])
        self.assertEqual(self.org.undo(moved["id"]), self.org.history()[0])

    def test_manifest_obeys_new_exclusions_before_matching_and_pagination(self):
        source = self.write("a/secret.txt", b"private example")
        hidden = self.service.import_path(source)["id"]
        for name in ("ab/file.txt", "c/open.txt"):
            self.service.import_path(self.write(name, b"public example"))
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO app_settings VALUES (?,?)",
                ("private_archive_prefixes", json.dumps(["a/"])),
            )
        first = self.org.manifest(limit=1)
        self.assertEqual([r["path"] for r in first["items"]], ["ab/file.txt"])
        self.assertTrue(first["has_more"])
        second = self.org.manifest("documents", limit=1, offset=1)
        self.assertEqual([r["path"] for r in second["items"]], ["c/open.txt"])
        self.assertFalse(second["has_more"])
        for query in ("secret", hidden):
            self.assertEqual(self.org.manifest(query)["items"], [])
        self.assertTrue(source.exists())
        with self.db.connect() as c:
            c.execute("UPDATE app_settings SET value='!' WHERE name='private_archive_prefixes'")
        with self.assertRaisesRegex(ValueError, "Invalid private"):
            self.org.manifest()

    def test_manifest_matches_unicode_names_without_modifying_display_paths(self):
        name = "Straße/CAFE\u0301.txt"
        self.service.import_path(self.write(name, b"sample"))
        for query in ("STRASSE", "café", "CAFE\u0301", "straße/café"):
            with self.subTest(query=query):
                self.assertEqual([r["path"] for r in self.org.manifest(query)["items"]], [name])

    def test_manifest_hides_legacy_exclusions_and_sibling_roots_without_opening_files(self):
        item = self.service.import_path(self.write("visible.txt", b"public example"))
        excluded = [
            self.inbox / "photo.jpg",
            self.inbox / "messages/inbox/test/photos/123",
            self.inbox / ".hidden/legacy.txt",
            self.inbox / "partial.download",
            self.inbox.with_name(self.inbox.name + "-old") / "private.txt",
            self.inbox.with_name(self.inbox.name + "0") / "private.txt",
        ]
        with self.db.connect() as c:
            c.executemany(
                "INSERT INTO import_inputs VALUES (?,?,?)",
                [(str(path), "old", item["id"]) for path in excluded],
            )
        with patch.object(self.service.inbox_files, "opened", side_effect=AssertionError("opened")):
            found = self.org.manifest(item["id"])
        self.assertEqual([r["path"] for r in found["items"]], ["visible.txt"])

    def test_refuses_stale_digest_conflicts_links_and_changed_content(self):
        path = self.write("sub/n.txt", b"kept")
        digest = self.org.preview("sub/n.txt")["sha256"]
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.org.move("sub/n.txt", digest)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.org.ingest("sub/n.txt", digest)
        path.write_bytes(b"kept")
        target = self.write("Sorted/documents/n.txt", b"existing")
        self.assertFalse(self.org.preview("sub/n.txt")["can_move"])
        with self.assertRaises(FileExistsError):
            self.org.move("sub/n.txt", digest)
        self.assertEqual(target.read_bytes(), b"existing")
        target.unlink()
        target.symlink_to(self.root / "outside")
        with self.assertRaises(FileExistsError):
            self.org.move("sub/n.txt", digest)
        target.unlink()
        moved = self.org.move("sub/n.txt", digest)
        path.write_text("occupied")
        with self.assertRaises(FileExistsError):
            self.org.undo(moved["id"])
        path.unlink()
        target.write_text("edited")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.org.undo(moved["id"])
        self.assertFalse(path.exists())
        self.assertEqual(target.read_text(), "edited")
        target.write_bytes(b"kept")
        self.assertEqual(self.org.undo(moved["id"])["state"], "undone")

    def test_journal_recovers_after_rename_before_commit(self):
        self.write("file.txt", b"durable")
        digest = self.org.preview("file.txt")["sha256"]
        with patch.object(self.org, "_update", side_effect=OSError("simulated shutdown")):
            with self.assertRaisesRegex(OSError, "shutdown"):
                self.org.move("file.txt", digest)
        restarted = InboxOrganizer(self.service)
        self.assertEqual(restarted.history()[0]["state"], "moving")
        moved = restarted.move("file.txt", digest)
        self.assertEqual(moved["state"], "moved")
        self.assertEqual(len(restarted.history()), 1)
        self.assertEqual(restarted.undo(moved["id"])["state"], "undone")

    def test_edit_during_move_never_binds_the_old_digest_to_new_bytes(self):
        self.check_edit_during_rename(undo=False)

    def test_edit_during_undo_never_binds_the_old_digest_to_new_bytes(self):
        self.check_edit_during_rename(undo=True)

    def check_edit_during_rename(self, undo):
        source = self.write("file.txt", b"oldword")
        digest = self.service.import_path(source)["id"]
        if undo:
            moved = self.org.move("file.txt", digest)
        target = "file.txt" if undo else "Sorted/documents/file.txt"

        def edit(*args):
            no_replace(*args)
            item = self.inbox / target
            old = item.stat()
            item.write_bytes(b"newword")
            os.utime(item, ns=(old.st_atime_ns, old.st_mtime_ns + 1_000_000_000))

        with (
            patch("jarvis.inbox_organizer.no_replace", edit),
            self.assertRaisesRegex(ValueError, "changed"),
        ):
            if undo:
                self.org.undo(moved["id"])
            else:
                self.org.move("file.txt", digest)

        review = self.org.preview(target)
        self.assertFalse(review["in_manifest"])
        self.assertFalse(review["duplicate"])
        self.assertNotEqual(review["sha256"], digest)
        self.assertEqual((self.inbox / target).read_bytes(), b"newword")
        self.assertEqual((self.service.originals / digest).read_bytes(), b"oldword")
        watcher = InboxWatcher(self.service)
        watcher.poll()
        watcher.poll()
        self.assertTrue(self.org.preview(target)["in_manifest"])
        self.assertEqual(len(self.db.lexical_search("newword")), 1)

    def test_content_inspection_and_incremental_archive_ingestion(self):
        chat = [
            {
                "mapping": {
                    "m": {
                        "message": {
                            "id": "m",
                            "author": {"role": "user"},
                            "content": {"parts": ["My fixture"]},
                        }
                    }
                },
                "id": "chat",
                "title": "fixture",
            }
        ]
        with zipfile.ZipFile(self.inbox / "disguised.bin", "w") as archive:
            archive.writestr("export.json", json.dumps(chat))
            archive.writestr("random.png", b"binary")
        peek = self.org.preview("disguised.bin")
        self.assertEqual((peek["category"], peek["archive_members"]), ("chatgpt", 2))
        self.assertFalse((self.inbox / "export.json").exists())
        result = self.org.ingest(peek["path"], peek["sha256"])
        self.assertEqual((result["records"], result["status"]), (1, "complete"))
        self.assertEqual(result["ignored_images"], 1)
        self.assertEqual(self.org.manifest("chatgpt")["items"][0]["path"], "disguised.bin")
        self.write("renamed", b"\x89PNG\r\n\x1a\nexample")
        with self.assertRaisesRegex(ValueError, "skips image"):
            self.org.preview("renamed")
        self.write("payload.dat", b'[{"html_url":"https://github.com/fixture"}]')
        self.assertEqual(self.org.preview("payload.dat")["category"], "github")
        with zipfile.ZipFile(self.inbox / "export.zip", "w") as archive:
            archive.writestr(
                "your_instagram_activity/messages/inbox/friend/message_1.json", '{"messages":[]}'
            )
        self.assertEqual(self.org.preview("export.zip")["category"], "instagram")
        with zipfile.ZipFile(self.inbox / "weird.bin", "w") as archive:
            archive.writestr("[Content_Types].xml", "content")
            archive.writestr("word/document.xml", "word")
        self.assertEqual(self.org.preview("weird.bin")["category"], "documents")

    def test_guarded_archives_are_never_extracted(self):
        with zipfile.ZipFile(self.inbox / "bad.zip", "w") as archive:
            archive.writestr("../outside.txt", "blocked")
        with self.assertRaisesRegex(ValueError, "escaping"):
            self.org.preview("bad.zip")
        for fmt in ("tar", "tar.gz"):
            path = self.inbox / f"bad.{fmt}"
            with tarfile.open(path, "w:gz" if fmt.endswith("gz") else "w") as archive:
                link = tarfile.TarInfo("link")
                link.type = tarfile.SYMTYPE
                link.linkname = "../outside"
                archive.addfile(link)
            with self.assertRaisesRegex(ValueError, "links"):
                self.org.preview(path.name)
        self.assertFalse((self.root / "outside.txt").exists())
        oversized = self.inbox / "large.tar"
        with tarfile.open(oversized, "w") as archive:
            data = bytes(9 * 1024**2)
            entry = tarfile.TarInfo("large.bin")
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
        peek = self.org.preview(oversized.name)
        self.assertFalse(peek["archive_scan_complete"])
        self.assertFalse(peek["can_move"])
        self.assertEqual(self.org.ingest(oversized.name, peek["sha256"])["status"], "complete")
        self.assertTrue(self.org.preview(oversized.name)["can_move"])

    def test_background_limits_and_undo_survive_restart(self):
        self.assertFalse(self.org.limits()["auto_sort"])
        self.org.set_limits(1, 1, auto_sort=True)
        for i in range(3):
            self.write(f"{i}.txt", str(i).encode())
        watcher = InboxWatcher(self.service)
        watcher.poll()
        self.assertEqual(self.org.manifest()["items"], [])
        watcher.poll()
        self.assertEqual(len(self.org.history()), 1)
        for _ in range(12):
            watcher.poll()
        self.assertEqual(len(self.org.history()), 3)
        restored = self.org.undo(self.org.history()[0]["id"])["path"]
        restarted = InboxWatcher(self.service)
        for _ in range(12):
            restarted.poll()
        self.assertTrue((self.inbox / restored).exists())
        self.assertEqual(len(self.org.history()), 3)
        with self.assertRaises(ValueError):
            self.org.set_limits(1, 0)
        self.assertTrue(self.org.set_limits(1, 2)["auto_sort"])

    def test_enabling_auto_sort_processes_an_already_ingested_path(self):
        item = self.write("backlog.txt", b"Already known")
        watcher = InboxWatcher(self.service)
        watcher.poll()
        watcher.poll()
        self.assertTrue(item.exists())
        self.assertEqual(len(self.org.manifest()["items"]), 1)
        self.org.set_limits(1, 1, auto_sort=True, auto_sort_scope="all")
        watcher.poll()
        watcher.poll()
        self.assertFalse(item.exists())
        self.assertEqual(self.org.manifest()["items"][0]["path"], "Sorted/documents/backlog.txt")
        self.assertTrue((self.inbox / "Sorted/documents/backlog.txt").is_file())

    def test_new_arrivals_scope_preserves_the_backlog_even_after_restart(self):
        backlog = self.write("backlog.txt", b"Already present at activation")
        occupied = self.write("Sorted/documents/report.txt", b"Keep this destination")
        self.org.set_limits(1, 4, auto_sort=True, auto_sort_scope="new")

        # Editing a grandfathered path does not turn it into a new arrival.
        backlog.write_bytes(b"Backlog file received a correction")
        fresh = self.write("fresh.txt", b"Shared import contents")
        duplicate = self.write("duplicate.txt", fresh.read_bytes())
        colliding = self.write("report.txt", b"Different contents")

        watcher = InboxWatcher(self.service)
        for _ in range(8):
            watcher.poll()

        self.assertEqual(backlog.read_bytes(), b"Backlog file received a correction")
        self.assertEqual(occupied.read_bytes(), b"Keep this destination")
        self.assertEqual(colliding.read_bytes(), b"Different contents")
        self.assertFalse(fresh.exists())
        self.assertFalse(duplicate.exists())
        moved = {move["path"]: move for move in self.org.history()}
        self.assertEqual(set(moved), {"fresh.txt", "duplicate.txt"})
        self.assertEqual(moved["fresh.txt"]["sha256"], moved["duplicate.txt"]["sha256"])
        self.org.undo(moved["fresh.txt"]["id"])

        restarted = InboxWatcher(self.service)
        next_arrival = self.write("later.txt", b"Arrived after restart")
        for _ in range(8):
            restarted.poll()
        self.assertTrue(backlog.exists())
        self.assertTrue(fresh.exists())
        self.assertFalse(next_arrival.exists())
        self.assertTrue((self.inbox / "Sorted/documents/later.txt").is_file())

    def test_watcher_retries_after_limits_read_error(self):
        watcher = InboxWatcher(self.service)
        limits = dict(self.org.limits(), poll_seconds=7)
        waits = []

        def tick(seconds):
            waits.append(seconds)
            if len(waits) >= 2:
                watcher.stop.set()

        with (
            patch.object(InboxOrganizer, "limits", side_effect=[OSError("busy"), limits]),
            patch.object(watcher.stop, "wait", side_effect=tick),
        ):
            watcher.run()
        self.assertEqual(waits, [3, 7])

    def test_watcher_defers_new_import_while_a_call_holds_the_model_lock(self):
        source = self.write("arrival.txt", b"Arrived during a call")
        watcher = InboxWatcher(self.service)
        watcher.poll()
        with open(str(self.db.path) + ".agent.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            watcher.poll()
            self.assertEqual(self.org.manifest()["items"], [])
            self.assertTrue(source.exists())
        watcher.poll()
        self.assertEqual(self.org.manifest()["items"][0]["path"], source.name)

    def test_bulk_review_accounts_for_collisions_and_blockers(self):
        self.write("a/report.txt", b"Fixture A")
        self.write("b/report.txt", b"Fixture B")
        self.write("first.txt", b"Equal bytes")
        self.write("second.txt", b"Equal bytes")
        self.write("Sorted/documents/already.txt", b"Sorted")
        self.write("new/already.txt", b"Different")
        self.write("damaged.zip", b"Invalid ZIP")
        self.write("unknown.bin", b"\0\xff\x00")
        large = self.write("too-large.bin", b"")
        with large.open("rb+") as stream:
            stream.truncate(self.settings.import_max_mb * 1024**2 + 1)
        batch = InboxBatch(self.org)
        id = batch.create()
        batch.build(id)
        result = batch.page(id)
        self.assertEqual(
            result["counts"],
            {
                "blocked": 1,
                "conflict": 3,
                "in-place": 1,
                "oversize": 1,
                "ready": 2,
                "unclassified": 1,
            },
        )
        self.assertEqual(result["selected"], 2)
        self.assertEqual(len([x for x in result["items"] if x.get("duplicate_in_plan")]), 1)
        self.assertTrue(batch.page(id, limit=5)["has_more"])
        self.assertEqual(len(batch.page(id, limit=5, offset=5)["items"]), 4)
        self.assertEqual(self.org.history(), [])
        self.assertTrue(large.is_file())

    def test_bulk_apply_resumes_renamed_items_and_undo_retries_collisions(self):
        moved_file = self.write("first.txt", b"Journaled")
        untouched = self.write("exclude.txt", b"User removed")
        changed = self.write("changed.txt", b"Reviewed bytes")
        second = self.write("second.txt", b"Also approved")
        batch = InboxBatch(self.org)
        id = batch.create()
        batch.build(id)
        items = {item["path"]: item for item in batch.page(id)["items"]}
        batch.select(items["exclude.txt"]["id"], False)
        changed.write_bytes(b"New bytes")
        batch._state(batch._get(id, PLAN), "applying")
        moving = items["first.txt"]
        moving["status"] = "applying"
        batch._save("inbox-plan-item", moving)
        with patch.object(self.org, "_update", side_effect=InterruptedError("shutdown")):
            with self.assertRaises(InterruptedError):
                self.org.move(
                    moving["path"],
                    moving["sha256"],
                    expected_destination=moving["destination"],
                    batch_id=id,
                )
        restarted = InboxBatch(InboxOrganizer(self.service))
        restarted.apply(id)
        self.assertEqual(restarted.page(id)["counts"], {"move-blocked": 1, "moved": 2, "ready": 1})
        self.assertEqual(len(self.org.history()), 2)
        self.assertTrue(untouched.exists())
        self.assertFalse(second.exists())
        self.assertEqual(changed.read_bytes(), b"New bytes")
        moved_file.write_bytes(b"New destination occupant")
        restarted.undo(id)
        self.assertEqual(restarted.page(id)["state"], "undoing")
        self.assertEqual(moved_file.read_bytes(), b"New destination occupant")
        self.assertEqual(second.read_bytes(), b"Also approved")
        moved_file.unlink()
        restarted.undo(id)
        self.assertEqual(restarted.page(id)["state"], "undone")
        self.assertEqual(moved_file.read_bytes(), b"Journaled")

    def test_actual_agent_tool_catalog_and_approval_policies(self):
        self.write("item.txt", b"local fixture")
        tools = JarvisAgent.create(self.settings).tools
        self.assertIn("inbox_list", {s["function"]["name"] for s in tools.schemas})
        allowed = {s["function"]["name"] for s in tools.schemas}
        self.assertEqual(
            tools.requested_read_tool("Please use `inbox_list`.", allowed), "inbox_list"
        )
        self.assertIsNone(tools.requested_read_tool("Use inbox_move for item.txt", allowed))
        self.assertIsNone(
            tools.requested_read_tool("Use learning_qwen4_status", {"search_knowledge"})
        )
        args = {"path": "item.txt"}

        def decode(*args, **kwargs):
            return json.loads(tools.execute(*args, **kwargs))

        peek = decode("inbox_preview", args, lambda *_: False)
        self.assertTrue(peek["ok"])
        args["sha256"] = peek["result"]["sha256"]
        self.assertFalse(decode("inbox_move", args, lambda *_: False)["ok"])
        dataset = decode("learning_qwen4_status", {}, lambda *_: False)["result"]
        self.assertEqual(dataset["train_count"], 0)
        self.assertFalse(dataset["trial_ready"])
        coverage = decode("inbox_instagram_senders", {}, lambda *_: False)["result"]
        self.assertEqual(coverage["threads"], 0)
        self.assertNotIn("conversations", coverage)
        self.assertFalse(
            decode(
                "inbox_instagram_senders", {}, lambda *_: False, knowledge_filters={"project_id": 7}
            )["ok"]
        )
        approve_args = {"digest": dataset["digest"]}
        self.assertFalse(decode("learning_prepare_qwen4", approve_args, lambda *_: False)["ok"])
        self.assertFalse(
            decode(
                "learning_qwen4_status", {}, lambda *_: True, knowledge_filters={"project_id": 7}
            )["ok"]
        )
        self.assertFalse(
            decode(
                "inbox_preview",
                {"path": "item.txt"},
                lambda *_: True,
                knowledge_filters={"project_id": 7},
            )["ok"]
        )
        moved = decode("inbox_move", args, lambda *_: True)["result"]
        self.assertEqual(moved["state"], "moved")
        read_only = ToolExecutor(
            self.workspace, self.db, self.retriever, "read-only", inbox=self.org
        )
        self.assertNotIn("inbox_undo", {s["function"]["name"] for s in read_only.schemas})
        self.assertNotIn(
            "learning_prepare_qwen4", {s["function"]["name"] for s in read_only.schemas}
        )
        self.assertFalse(
            json.loads(read_only.execute("inbox_undo", {"id": moved["id"]}, lambda *_: True))["ok"]
        )
        self.assertTrue(decode("inbox_undo", {"id": moved["id"]}, lambda *_: True)["ok"])

    def test_archive_coverage_uses_indexed_origins_and_preserves_source(self):
        archive_path = self.inbox / "instagram-export.zip"
        messages = {
            "participants": [{"name": "Fixture owner"}, {"name": "Fixture contact"}],
            "thread_path": "inbox/fixture_1",
            "messages": [
                {
                    "sender_name": sender,
                    "timestamp_ms": 1700000000000 + i * 1000,
                    "content": "Synthetic message " + str(i),
                }
                for i, sender in enumerate(("Fixture owner", "Fixture contact"))
            ],
        }
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr(
                "your_instagram_activity/messages/inbox/fixture_1/message_1.json",
                json.dumps(messages),
            )
            archive.writestr("photos/photo.png", b"example attachment")
        self.service.import_path(archive_path)
        with self.db.connect() as connection:
            connection.execute(
                "INSERT INTO import_identities(platform,author,created_at) VALUES('instagram','Fixture owner','fixture')"
            )
            connection.execute(
                """INSERT INTO record_origins(import_id,record_id,member,locator)
                   SELECT o.import_id,o.record_id,o.member,'duplicate origin'
                   FROM record_origins o JOIN import_records r ON r.id=o.record_id WHERE r.kind='message'"""
            )
        copy = self.write("instagram-copy.zip", archive_path.read_bytes())
        self.service.import_path(copy)
        self.write("broken.zip", b"bad archive")

        report = inventory(self.org)
        self.assertEqual(report["unique_archives"], 1)
        by_path = {item["path"]: item for item in report["items"]}
        self.assertEqual(by_path["broken.zip"]["status"], "error")
        item = by_path[archive_path.name]
        self.assertEqual(item["status"], "complete")
        self.assertEqual(item["category"], "instagram")
        self.assertTrue(item["references"])
        self.assertEqual(item["counts"], by_path[copy.name]["counts"])
        self.assertEqual(
            {row["sender"]: row["count"] for row in item["counts"] if row["kind"] == "message"},
            {"owner": 1, "other-or-unverified": 1},
        )
        self.assertTrue(archive_path.exists())
        tools = JarvisAgent.create(self.settings).tools
        search = json.loads(
            tools.execute(
                "search_knowledge",
                {
                    "query": "Synthetic message",
                    "platform": "instagram",
                    "author": "Fixture owner",
                },
                lambda *_: False,
            )
        )
        self.assertTrue(search["ok"], search)
        self.assertEqual({row["author"] for row in search["result"]}, {"Fixture owner"})
