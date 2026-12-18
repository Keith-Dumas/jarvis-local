"""Exercise the inbox image policy with disposable inputs and a synthetic database."""

import hashlib
import io
import json
import os
import stat
import tarfile
import threading
import zipfile
from email.message import Message
from types import SimpleNamespace
from unittest.mock import patch

import test_release

from jarvis.import_service import ImportService, InboxWatcher
from jarvis.import_web import route
from jarvis.importers.git_export import GitStager
from jarvis.inbox_batch import InboxBatch
from jarvis.inbox_images import IMAGE_SAMPLE, image_suffix
from jarvis.inbox_organizer import InboxOrganizer

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels" * 512


class InboxImageTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.service = ImportService(self.settings, self.db)
        self.org = InboxOrganizer(self.service)
        self.inbox = self.settings.inbox

    def test_loose_photos_never_hashed_moved_or_indexed(self):
        files = {
            "picture.JpEg": b"opaque",
            "camera.AVIF": b"other",
            "image.txt": PNG,
            "renamed": b"GIF89a",
        }
        for name, data in files.items():
            (self.inbox / name).write_bytes(data)
        folder = self.inbox / "photos.jpg"
        folder.mkdir()
        (folder / "notes.txt").write_text("Synthetic journal")
        watcher = InboxWatcher(self.service)
        with patch("jarvis.inbox_images.os.pread", wraps=os.pread) as read:
            self.assertEqual([r["path"] for r in self.org.discover()["items"]], ["photos.jpg"])
            self.assertEqual([p.name for p, _ in self.service.eligible_paths()], ["notes.txt"])
            self.assertEqual(read.call_count, 3)
            watcher.poll()
            self.assertEqual(read.call_count, 3)
        with patch.object(self.service, "preserve", wraps=self.service.preserve) as preserve:
            watcher.poll()
            self.assertEqual(preserve.call_count, 1)
            self.assertEqual(
                [r["path"] for r in self.org.manifest()["items"]], ["photos.jpg/notes.txt"]
            )
            for name, data in files.items():
                with self.subTest(name=name):
                    digest = hashlib.sha256(data).hexdigest()
                    for action, args in (
                        (self.org.preview, (name,)),
                        (self.org.ingest, (name, digest)),
                        (self.org.move, (name, digest)),
                    ):
                        with self.assertRaisesRegex(ValueError, "skips image"):
                            action(*args)
                    self.assertEqual((self.inbox / name).read_bytes(), data)
            self.assertEqual(preserve.call_count, 1)
        batch = InboxBatch(self.org)
        plan = batch.create()
        batch.build(plan)
        self.assertEqual([r["path"] for r in batch.page(plan)["items"]], ["photos.jpg/notes.txt"])
        (self.inbox / "renamed").write_bytes(b"normal")
        self.assertEqual(
            {p.name for p, _ in self.service.eligible_paths()}, {"notes.txt", "renamed"}
        )

    def test_signatures_are_specific(self):
        for data in (
            PNG,
            b"\xff\xd8\xff",
            b"II*\x00",
            b"MM\x00*",
            b"GIF87a",
            b"RIFF0000WEBP",
            b"\x00\x00\x00\x18ftypavif",
            b"\x00\x00\x00\x18ftypheic",
            b"\xff\x0a",
            b'\xef\xbb\xbf <?xml version="1.0"?>\n<!-- file -->\n<svg width="10"/>',
        ):
            self.assertTrue(image_suffix(data), data[:16])
        for data in (
            b"notes about <svg>",
            b"BM is a prefix",
            b"RIFF0000WAVE",
            b"\x00\x00\x00\x18ftypmp42",
        ):
            self.assertFalse(image_suffix(data))

    def test_mixed_zip_keeps_conversation_order_and_original_without_reading_pictures(self):
        path = self.inbox / "instagram-export.zip"
        messages = {
            "participants": [{"name": "Alice"}, {"name": "Ben"}],
            "thread_path": "inbox/example",
            "messages": [
                {"sender_name": "Alice", "timestamp_ms": 1000, "content": "Before"},
                {
                    "sender_name": "Ben",
                    "timestamp_ms": 2000,
                    "photos": [{"uri": "media/example.PNG"}],
                },
                {
                    "sender_name": "Alice",
                    "timestamp_ms": 3000,
                    "content": "After",
                    "photos": [{"uri": "media/example.PNG"}],
                },
            ],
        }
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("media/example.PNG", PNG)
            archive.writestr("media/undisclosed", PNG)
            archive.writestr(
                "your_instagram_activity/messages/inbox/example/message_1.json",
                json.dumps(messages),
            )
        before = path.read_bytes()
        reads = []
        read = zipfile.ZipExtFile.read

        def track(stream, size=-1):
            if stream.name.startswith("media/"):
                reads.append((stream.name, size))
            return read(stream, size)

        with patch.object(zipfile.ZipExtFile, "read", track):
            result = self.service.import_path(path)
        self.assertEqual(result["status"], "complete", result["report"])
        self.assertEqual(reads, [("media/undisclosed", IMAGE_SAMPLE)])
        self.assertEqual(result["report"]["ignored_images"], 2)
        self.assertEqual(result["report"]["categories"], {"instagram/message": 3})
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual((self.service.originals / result["id"]).read_bytes(), before)
        self.assertTrue(self.service.import_path(path)["duplicate"])
        retry = self.service.retry(result["id"])
        self.assertEqual(retry["report"]["ignored_images"], 2)
        self.assertEqual(retry["report"]["new_records"], 0)
        with self.db.connect() as c:
            texts = [
                r[0] for r in c.execute("SELECT content FROM import_records ORDER BY occurred_at")
            ]
        self.assertEqual(texts, ["Before", "[Attachment or event; see retained original]", "After"])

    def test_tar_stream_skips_images_without_losing_following_text_or_prefix(self):
        path = self.inbox / "data.tar.gz"
        text = b"First " + b"ordinary text " * 200 + b"last"
        with tarfile.open(path, "w:gz") as archive:
            for name, data in (("folder/image.cr3", PNG), ("screen.dat", PNG), ("after.txt", text)):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        result = self.service.import_path(path)
        self.assertEqual(result["status"], "complete", result["report"])
        self.assertEqual(result["report"]["ignored_images"], 2)
        with self.db.connect() as c:
            rows = c.execute("SELECT content FROM import_records").fetchall()
        self.assertEqual([r[0] for r in rows], [text.decode()])

    def test_named_images_still_undergo_archive_safety_validation(self):
        for kind in ("escape", "link", "duplicate"):
            with self.subTest(kind=kind):
                path = self.inbox / (kind + ".zip")
                with zipfile.ZipFile(path, "w") as archive:
                    archive.writestr("note.txt", "Must not commit")
                    if kind == "link":
                        link = zipfile.ZipInfo("image.png")
                        link.external_attr = (stat.S_IFLNK | 0o777) << 16
                        archive.writestr(link, "note.txt")
                    elif kind == "duplicate":
                        archive.writestr("image.png", PNG)
                        archive.writestr("./image.png", PNG)
                    else:
                        archive.writestr("../image.png", PNG)
                self.assertEqual(self.service.import_path(path)["status"], "error")
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM import_records").fetchone()[0], 0)

    def test_image_only_zip_and_explicit_non_inbox_import(self):
        path = self.inbox / "photos.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("picture.gif", b"GIF87a")
        result = self.service.import_path(path)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["report"]["records"], 0)
        self.assertEqual(result["report"]["ignored_images"], 1)
        outside = self.root / "manual.png"
        outside.write_bytes(PNG)
        imported = self.service.import_path(outside)
        self.assertEqual(imported["report"]["records"], 1)
        self.assertEqual(self.service.retry(imported["id"])["report"]["records"], 1)
        self.assertTrue(outside.exists())

    def test_git_snapshot_skips_image_blobs(self):
        stager = GitStager(self.root / "git", skip_images=True)
        stager.repos["example.git"] = self.root
        tree = b"".join(
            b"100644 blob " + b"a" * 40 + b" 6\t" + name + b"\x00"
            for name in (b"a.jpg", b"b", b"note.md")
        )
        warnings = []
        with patch(
            "jarvis.importers.git_export.git_read", side_effect=[tree, b"GIF89a", b"Hello!"]
        ):
            records = list(stager.records(warnings))
        self.assertFalse(warnings)
        self.assertEqual(stager.ignored_images, 2)
        self.assertEqual([r.content for r, _ in records], ["Hello!"])

    def test_uploaded_zip_private_media_bypasses_preview_and_watcher(self):
        folder = "your_instagram_activity/messages/inbox/pair/"
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO app_settings VALUES (?,?)",
                ("private_archive_prefixes", json.dumps([folder + "videos/"])),
            )
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as export:
            export.writestr(folder + "photos/123", b"fixture")
            export.writestr(folder + "videos/456.mp4", b"fixture")
            export.writestr(folder + "videos/789.json", b"fixture")
        headers = Message()
        headers["Content-Type"] = "application/octet-stream"
        headers["Content-Length"] = str(data.tell())
        data.seek(0)
        app = SimpleNamespace(imports=self.service, upload_lock=threading.Lock())
        handler = SimpleNamespace(
            path="/api/import-upload?name=example.zip",
            headers=headers,
            rfile=data,
            server=SimpleNamespace(app=app),
            _json=lambda result, status: self.assertEqual(status, 202),
        )
        with patch.object(zipfile.ZipFile, "open", side_effect=AssertionError("read media")):
            route(handler, "POST", "/api/import-upload")
            watcher = InboxWatcher(self.service)
            watcher.poll()
            watcher.poll()
        with self.db.connect() as c:
            status, report = c.execute("SELECT status, report FROM imports").fetchone()
            self.assertEqual(status, "complete")
            self.assertEqual(json.loads(report)["ignored_private"], 2)
            self.assertEqual(json.loads(report)["ignored_images"], 1)
            self.assertEqual(c.execute("SELECT count(*) FROM import_records").fetchone()[0], 0)

    def test_rejected_uploads_leave_no_queued_or_partial_files(self):
        app = SimpleNamespace(imports=self.service, upload_lock=threading.Lock())
        headers = Message()
        headers["Content-Type"] = "application/octet-stream"
        headers["Content-Length"] = str(len(PNG))
        for name in ("picture.JPEG", "data.bin"):
            handler = SimpleNamespace(
                path="/api/import-upload?name=" + name,
                headers=headers,
                rfile=io.BytesIO(PNG),
                server=SimpleNamespace(app=app),
            )
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "skips image"):
                route(handler, "POST", "/api/import-upload")
            self.assertFalse(app.upload_lock.locked())
            self.assertEqual(list(self.inbox.iterdir()), [])
