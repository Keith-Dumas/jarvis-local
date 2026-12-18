"""Synthetic archives and temporary SQLite databases only."""

import io
import json
import tarfile
import zipfile
from unittest.mock import patch

import test_release

from jarvis.background import BackgroundJobs
from jarvis.import_service import ImportService
from jarvis.importers.archives import members
from jarvis.inbox_classification import inspect_file
from jarvis.inbox_organizer import InboxOrganizer

THREAD = "your_instagram_activity/messages/inbox/example/"
PRIVATE = "legacy/Thread_%/photos/"
VIDEOS = THREAD + "videos/"


class PrivateArchiveImages(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.imports = ImportService(self.settings, self.db)
        self.jobs = BackgroundJobs(self.agent)
        self.ocr = self.jobs.ocr

    def test_instagram_media_never_opened_on_ingest_or_retry(self):
        path = self.settings.inbox / "instagram-export.zip"
        images = [
            THREAD + "photos/1234567890123456",
            THREAD + "gifs/animated.gif",
            THREAD + "photos/./misleading.json",
            "messages/archived_threads/sample/gifs/123",
            "./messages/message_requests/sample/photos/album/456",
            "root/messages/archived/sample/GIFS/file.bin",
        ]
        messages = {
            "participants": [{"name": "A"}, {"name": "B"}],
            "thread_path": "inbox/example",
            "messages": [
                {"sender_name": "A", "timestamp_ms": 1000, "content": "Before"},
                {"sender_name": "B", "timestamp_ms": 2000, "photos": [{"uri": images[0]}]},
                {"sender_name": "A", "timestamp_ms": 3000, "content": "After"},
            ],
        }
        with zipfile.ZipFile(path, "w") as archive:
            for name in images:
                archive.writestr(name, b"opaque test fixture")
            archive.writestr(THREAD + "message_1.json", json.dumps(messages))
        opened = []
        original = zipfile.ZipFile.open

        def track(archive, member, *args, **kwargs):
            opened.append(getattr(member, "filename", member))
            return original(archive, member, *args, **kwargs)

        with patch.object(zipfile.ZipFile, "open", track):
            self.assertEqual(inspect_file(path, path.name)["category"], "instagram")
            result = self.imports.import_path(path)
            retry = self.imports.retry(result["id"])
            # Even older manual imports with skip_images=False preserve this boundary.
            entries = list(members(path, path.name))
        self.assertEqual({name for name in opened}, {THREAD + "message_1.json"})
        self.assertEqual(sum(item[3] is None for item in entries), len(images))
        for batch in (result, retry):
            self.assertEqual(batch["status"], "complete")
            self.assertEqual(batch["report"]["ignored_images"], len(images))
        with self.db.connect() as c:
            texts = [
                r[0] for r in c.execute("SELECT content FROM import_records ORDER BY occurred_at")
            ]
        self.assertEqual(texts, ["Before", "[Attachment or event; see retained original]", "After"])

    def test_validation_still_counts_skipped_media(self):
        path = self.root / "unsafe.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(THREAD + "photos/../../invalid", b"fixture")
        with self.assertRaisesRegex(ValueError, "escaping path"):
            list(members(path, path.name))
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(THREAD + "photos/123", b"fixture")
        with (
            patch("jarvis.importers.archives.MAX_EXPANDED", 4),
            self.assertRaisesRegex(ValueError, "extraction size limits"),
        ):
            list(members(path, path.name))

    def test_private_videos_skip_preview_staging_and_retry_with_other_videos_kept(self):
        self.protect(json.dumps([VIDEOS, THREAD + "photos/"]))
        path = self.settings.inbox / "instagram-export.zip"
        private = [
            VIDEOS + "clip.mp4",
            "./" + VIDEOS + "./secret.json",
            VIDEOS + "nested/12345678",
            THREAD + "photos/456",
        ]
        public = [
            THREAD.replace("example", "example2") + "videos/visible.mp4",
            THREAD + "videos_backup/visible2.mp4",
        ]
        with zipfile.ZipFile(path, "w") as archive:
            for name in private + public:
                archive.writestr(name, b"fixture")
        opened = []
        original = zipfile.ZipFile.open

        def track(archive, member, *args, **kwargs):
            opened.append(getattr(member, "filename", member))
            return original(archive, member, *args, **kwargs)

        organizer = InboxOrganizer(self.imports)
        with patch.object(zipfile.ZipFile, "open", track):
            preview = organizer.preview(path.name)
            result = organizer.ingest(path.name, preview["sha256"])
            retry = self.imports.retry(result["sha256"])
        self.assertEqual(preview["archive_members"], len(private + public))
        self.assertEqual(preview["sample_members"], public)
        self.assertEqual(opened, public * 2)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["ignored_private"], len(private))
        self.assertEqual(result["ignored_images"], 0)
        self.assertEqual(retry["report"]["ignored_private"], len(private))
        self.assertEqual(retry["report"]["categories"], {"files/media": 2})
        self.assertEqual(retry["report"]["new_records"], 0)
        with self.db.connect() as c:
            origins = {r[0] for r in c.execute("SELECT member FROM record_origins")}
        self.assertEqual(origins, set(public))

    def test_new_privacy_rule_redacts_previous_previews_and_applies_to_legacy_retry(self):
        path = self.settings.inbox / "older-archive.zip"
        organizer = InboxOrganizer(self.imports)
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(VIDEOS + "clip.mp4", b"old fixture")
        batch = self.imports.import_path(path)
        self.assertTrue(organizer.preview(path.name)["sample_members"])
        self.protect(json.dumps([VIDEOS]))
        with patch.object(zipfile.ZipFile, "open", side_effect=AssertionError("opened video")):
            self.assertEqual(organizer.preview(path.name)["sample_members"], [])
            retry = self.imports.retry(batch["id"])
        self.assertEqual(retry["status"], "complete")
        self.assertEqual(retry["report"]["ignored_private"], 1)

    def test_private_video_in_tar_not_extracted(self):
        self.protect(json.dumps([VIDEOS]))
        path = self.root / "outside-inbox.tar.gz"
        with tarfile.open(path, "w:gz") as archive:
            member = tarfile.TarInfo(VIDEOS + "clip.mp4")
            member.size = 4
            archive.addfile(member, io.BytesIO(b"test"))
        with patch.object(
            tarfile.TarFile, "extractfile", side_effect=AssertionError("opened video")
        ):
            result = self.imports.import_path(path)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["report"]["ignored_private"], 1)
        self.assertEqual(result["report"]["file_metadata"]["sample_members"], [])

    def test_extracted_private_videos_never_sampled(self):
        member = VIDEOS + "example.mp4"
        path = self.settings.inbox / member
        path.parent.mkdir(parents=True)
        path.write_bytes(b"opaque fixture")
        organizer = InboxOrganizer(self.imports)
        self.protect(json.dumps([VIDEOS]))
        with patch("jarvis.inbox_images.os.pread", side_effect=AssertionError("sampled video")):
            self.assertEqual(list(self.imports.eligible_paths()), [])
            self.assertEqual(organizer.discover(THREAD.rstrip("/"))["items"], [])
            with self.assertRaisesRegex(ValueError, "Private inbox"):
                organizer.preview(member)
            with self.assertRaisesRegex(ValueError, "Private inbox"):
                self.imports.import_path(path)

    def test_no_traversal_of_extracted_instagram_photo_trees(self):
        for directory in ("photos", "gifs"):
            parent = self.settings.inbox / THREAD / directory
            parent.mkdir(parents=True)
            (parent / "opaque").write_bytes(b"fixture")
        (self.settings.inbox / THREAD / "keep.txt").write_text("hello")
        organizer = InboxOrganizer(self.imports)
        files = self.imports.inbox_files
        with patch.object(files, "opened", wraps=files.opened) as opened:
            self.assertEqual([p.name for p, _ in self.imports.eligible_paths()], ["keep.txt"])
            found = organizer.discover(THREAD.rstrip("/"))["items"]
            self.assertEqual([f["path"] for f in found], [THREAD + "keep.txt"])
            with self.assertRaises(ValueError):
                organizer.discover(THREAD + "photos")
            self.assertFalse(
                any(
                    "/photos" in call.args[0] or "/gifs" in call.args[0]
                    for call in opened.call_args_list
                )
            )

    def test_unpacked_thread_photos_not_sampled_or_imported(self):
        member = THREAD + "photos/1234567890123456"
        path = self.settings.inbox / member
        path.parent.mkdir(parents=True)
        path.write_bytes(b"opaque fixture")
        organizer = InboxOrganizer(self.imports)
        with patch("jarvis.inbox_images.os.pread", side_effect=AssertionError("sampled photo")):
            self.assertEqual(list(self.imports.eligible_paths()), [])
            with self.assertRaisesRegex(ValueError, "skips image"):
                organizer.preview(member)
            with self.assertRaisesRegex(ValueError, "skips image"):
                self.imports.import_path(path)

    def test_tar_skips_extensionless_images_and_keeps_following_text(self):
        path = self.root / "export.tar.gz"
        with tarfile.open(path, "w:gz") as archive:
            for name in (THREAD + "gifs/123", "after.txt"):
                info = tarfile.TarInfo(name)
                info.size = 4
                archive.addfile(info, io.BytesIO(b"test"))
        with patch.object(
            tarfile.TarFile, "extractfile", autospec=True, side_effect=tarfile.TarFile.extractfile
        ) as opened:
            result = list(members(path, path.name))
        self.assertEqual(opened.call_count, 1)
        self.assertIsNone(result[0][3])
        self.assertEqual(result[1][1], b"test")

    def seed(self):
        path = self.root / "older.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(PRIVATE + "one.png", b"one")
            archive.writestr("legacy/Thread123/photos/two.png", b"two")
            archive.writestr("legacy/thread_%/photos/three.png", b"three")
        batch = self.imports.import_path(path)
        records = self.ocr.candidates()["records"]
        self.assertEqual(len(records), 3)
        return batch["id"], next(r["id"] for r in records if r["title"] == "one.png")

    def protect(self, raw=json.dumps([PRIVATE])):
        with self.db.connect() as c:
            c.execute(
                "INSERT OR REPLACE INTO app_settings VALUES ('private_archive_prefixes',?)", (raw,)
            )

    def enqueue(self, record):
        with patch.object(
            self.ocr.engine, "doctor", return_value={"available": True, "languages": ["eng"]}
        ):
            job = self.jobs.enqueue("ocr", {"record_id": record}, {"last_page": 1})
        return next(j for j in self.jobs.list() if j["id"] == job)

    def test_exact_prefix_blocks_existing_records_and_already_queued_jobs(self):
        batch, record = self.seed()
        job = self.enqueue(record)
        self.protect()
        visible = {r["title"] for r in self.ocr.candidates()["records"]}
        self.assertEqual(visible, {"two.png", "three.png"})
        with patch("jarvis.ocr.copy_source") as original:
            with self.assertRaisesRegex(ValueError, "excluded"):
                self.ocr.source(record, batch, PRIVATE + "one.png")
            with self.assertRaisesRegex(ValueError, "excluded"):
                self.ocr.validate({"record_id": record}, {})
            self.jobs.step(job)
            self.assertEqual(self.jobs.list()[0]["status"], "error")
            original.assert_not_called()

    def test_private_origin_blocks_alias_and_existing_preview(self):
        batch, record = self.seed()
        job = self.enqueue(record)
        with (
            patch.object(self.ocr.engine, "pages", return_value=1),
            patch.object(
                self.ocr.engine,
                "extract",
                return_value={
                    "method": "tesseract",
                    "text": "fixture",
                    "preview": b"fixture",
                    "confidence": 99,
                },
            ),
        ):
            self.jobs.step(job)
        page = self.ocr.pages()["pages"][0]
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO record_origins VALUES (?,?,?,?)",
                (batch, record, "public/one.png", "binary"),
            )
        self.protect()
        with self.assertRaisesRegex(ValueError, "excluded"):
            self.ocr.source(record, batch, "public/one.png")
        self.assertEqual(self.ocr.pages(status="all")["pages"], [])
        with self.assertRaises(ValueError):
            self.ocr.page(page["id"])
        with self.assertRaises(ValueError):
            self.ocr.review(page["id"], page["revision"], "publish")

    def test_invalid_prefixes_block_ocr_instead_of_disabling_privacy(self):
        _, record = self.seed()
        for raw in ("invalid", "{}", "[1]", '["missing-slash"]', '["bad/../path/"]'):
            self.protect(raw)
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "OCR paused"):
                self.ocr.source(record)
        self.protect("[]")
        self.assertEqual(len(self.ocr.candidates()["records"]), 3)
