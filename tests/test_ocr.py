"""OCR integration uses synthetic files; no private library is opened."""

import io
import os
import sqlite3
import tarfile
import threading
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import test_release

from jarvis.background import BackgroundJobs
from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.ocr import OcrService
from jarvis.ocr_engine import OcrEngine
from jarvis.ocr_sources import copy_source
from jarvis.project_schema import PROJECT_SCHEMA
from jarvis.projects import ProjectService
from jarvis.streaming import Cancelled

FIXTURES = """
from PIL import Image, ImageDraw, ImageFont
font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',42)
images=[]
for text in ['CEDAR 7429 PROJECT NOTES', 'SECOND PAGE ORCHID 5186']:
 image=Image.new('RGB',(1500,600),'white')
 draw=ImageDraw.Draw(image)
 draw.text((70,100),text,fill='black',font=font)
 draw.text((70,200),'The next step is to test backup recovery.',fill='black',font=font)
 images.append(image)
images[0].save('/output/notes.png')
images[0].save('/output/scan.pdf',save_all=True,append_images=images[1:])
images[0].copy().save('/output/frames.tiff',save_all=True,append_images=[im.copy() for im in images[1:]])
Image.new('RGB',(600,400),'white').save('/output/blank.png')
"""


class OcrTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        # Optional native integration uses the local runtime without touching its data.
        self.runtime = patch.dict(
            os.environ, {"JARVIS_OCR_RUNTIME": str(Path.home() / ".local/share/jarvis/ocr-runtime")}
        )
        self.runtime.start()
        self.addCleanup(self.runtime.stop)
        self.imports = ImportService(self.settings, self.db)
        self.jobs = BackgroundJobs(self.agent)
        self.ocr = self.jobs.ocr

    def source(self, name="notes.png", raw=b"fixture"):
        path = self.root / name
        path.write_bytes(raw)
        batch = self.imports.import_path(path)
        return self.imports.store.records(import_id=batch["id"])["records"][0]["id"]

    def enqueue(self, record, **options):
        with patch.object(
            self.ocr.engine, "doctor", return_value={"available": True, "languages": ["eng"]}
        ):
            return self.jobs.enqueue("ocr", {"record_id": record}, options)

    def job(self, job_id):
        return next(j for j in self.jobs.list() if j["id"] == job_id)

    def fake_extract(self, record, text="Cedar UNIQUEOCR7429", **options):
        ident = self.enqueue(record, **options)
        with (
            patch.object(self.ocr.engine, "pages", return_value=2),
            patch.object(
                self.ocr.engine,
                "extract",
                return_value={
                    "text": text,
                    "preview": b"test-preview",
                    "method": "tesseract",
                    "confidence": 95.0,
                },
            ),
        ):
            self.jobs.step(self.job(ident))
        return ident

    def test_review_is_required_atomic_and_project_inherits_page(self):
        record = self.source()
        project = ProjectService(self.db).create("Cedar")
        ProjectService(self.db).pin(project, record)
        self.fake_extract(record, last_page=1)
        page = self.ocr.page(self.ocr.pages()["pages"][0]["id"])
        self.assertEqual(self.retriever.search("UNIQUEOCR7429", semantic=False), [])
        self.ocr.review(page["id"], page["revision"], "save", "Cedar CORRECTED7429")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.ocr.review(page["id"], page["revision"], "publish")
        result = self.ocr.review(page["id"], page["revision"] + 1, "publish")
        found = self.retriever.search(
            "CORRECTED7429", filters={"project_id": project}, semantic=False
        )
        self.assertEqual(found[0]["record_id"], result["record_id"])
        saved = self.imports.store.record(result["record_id"])
        self.assertEqual(saved["origins"][0]["locator"], "page 1 · tesseract · reviewed extraction")
        self.assertTrue(saved["metadata"]["user_corrected"])
        self.assertEqual(self.ocr.page(page["id"])["raw_text"], "Cedar UNIQUEOCR7429")
        self.assertEqual(self.db.list_memories(), [])
        with self.assertRaisesRegex(ValueError, "pending"):
            self.ocr.review(page["id"], page["revision"] + 2, "save", "Changed")
        ProjectService(self.db).pin(project, record, remove=True)
        self.assertEqual(
            self.retriever.search("CORRECTED7429", filters={"project_id": project}, semantic=False),
            [],
        )

    def test_pause_resume_cancel_retry_and_idempotent_overlap(self):
        record = self.source()
        ident = self.fake_extract(record)
        self.jobs.control(ident, "pause")
        self.jobs.step(self.job(ident))
        self.assertEqual(len(self.ocr.pages()["pages"]), 1)
        self.jobs.control(ident, "resume")
        with (
            patch.object(self.ocr.engine, "pages", return_value=2),
            patch.object(self.ocr.engine, "extract", side_effect=ValueError("broken decoder")),
        ):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "error")
        self.jobs.control(ident, "retry")
        with (
            patch.object(self.ocr.engine, "pages", return_value=2),
            patch.object(
                self.ocr.engine,
                "extract",
                return_value={
                    "text": "second",
                    "preview": b"fixture",
                    "method": "tesseract",
                    "confidence": 90,
                },
            ),
        ):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "complete")
        self.fake_extract(record, last_page=1)
        self.assertEqual(len(self.ocr.pages()["pages"]), 2)
        new = self.enqueue(record, last_page=2)
        with self.assertRaisesRegex(ValueError, "already"):
            self.enqueue(record)
        self.jobs.control(new, "cancel")
        self.jobs.step(self.job(new))
        self.assertEqual(self.job(new)["status"], "cancelled")

    def test_invalid_inputs_and_empty_page_review(self):
        record = self.source()
        for options in [
            {"last_page": 51},
            {"first_page": True},
            {"language": "../../eng"},
            {"layout": 1},
            {"force_ocr": "yes"},
            {"unknown": 1},
        ]:
            with self.assertRaises(ValueError):
                self.enqueue(record, **options)
        self.fake_extract(record, text="", last_page=1)
        page = self.ocr.pages()["pages"][0]
        with self.assertRaisesRegex(ValueError, "No text"):
            self.ocr.review(page["id"], 1, "publish")
        self.ocr.review(page["id"], 1, "discard")
        self.assertEqual(self.ocr.pages()["pages"], [])
        self.ocr.review(page["id"], 2, "restore")
        self.assertEqual(len(self.ocr.pages()["pages"]), 1)

    def test_zip_tar_sources_verify_hash_and_never_follow_links(self):
        for suffix in [".zip", ".tar.gz"]:
            path = self.root / ("export" + suffix)
            if suffix == ".zip":
                with zipfile.ZipFile(path, "w") as archive:
                    archive.writestr("images/notes.png", b"fixture")
            else:
                with tarfile.open(path, "w:gz") as archive:
                    info = tarfile.TarInfo("images/notes.png")
                    info.size = 7
                    archive.addfile(info, io.BytesIO(b"fixture"))
            batch = self.imports.import_path(path)
            record = self.imports.store.records(import_id=batch["id"])["records"][0]["id"]
            _, origin, expected = self.ocr.source(record, batch["id"])
            target = self.root / ("copied" + suffix)
            copy_source(
                self.imports.originals, batch, origin["member"], expected, target, threading.Event()
            )
            self.assertEqual(target.read_bytes(), b"fixture")
            with self.assertRaisesRegex(ValueError, "checksum"):
                copy_source(
                    self.imports.originals,
                    batch,
                    origin["member"],
                    "0" * 64,
                    self.root / ("bad" + suffix),
                    threading.Event(),
                )
        original = self.imports.originals / batch["id"]
        original.unlink()
        original.symlink_to(path)
        with self.assertRaises(OSError):
            copy_source(
                self.imports.originals,
                batch,
                origin["member"],
                expected,
                self.root / "link-output",
                threading.Event(),
            )

    def test_cancel_during_page_does_not_publish_preview(self):
        record = self.source()
        ident = self.enqueue(record, last_page=1)

        def cancelled(*args, **kwargs):
            self.jobs.control(ident, "pause")
            raise Cancelled("paused")

        with (
            patch.object(self.ocr.engine, "pages", return_value=1),
            patch.object(self.ocr.engine, "extract", side_effect=cancelled),
        ):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "paused")
        self.assertEqual(self.ocr.pages()["pages"], [])

    def test_native_images_scanned_pdf_frames_and_isolation(self):
        info = self.ocr.engine.doctor()
        if not info["available"]:
            self.skipTest(info["detail"])
        cancel = threading.Event()
        self.ocr.engine.run(["/usr/bin/python3", "-I", "-c", FIXTURES], self.root, cancel)
        for name, count in [
            ("notes.png", 1),
            ("scan.pdf", 2),
            ("frames.tiff", 2),
            ("blank.png", 1),
        ]:
            path = self.root / name
            batch = self.imports.import_path(path)
            record = self.imports.store.records(import_id=batch["id"])["records"][0]["id"]
            ident = self.enqueue(record, last_page=2)
            for _ in range(count):
                self.jobs.step(self.job(ident))
            job = self.job(ident)
            self.assertEqual(job["status"], "complete", job.get("error"))
            pages = self.ocr.pages(parent=record)["pages"]
            self.assertEqual(len(pages), count)
            texts = " ".join(self.ocr.page(p["id"])["text"] for p in pages)
            if name != "blank.png":
                self.assertIn("7429", texts)
            if count == 2:
                self.assertIn("5186", texts)
            if name == "blank.png":
                self.assertEqual(texts, "")
        output = self.ocr.engine.run(
            [
                "/usr/bin/python3",
                "-I",
                "-c",
                "import os,socket; assert not os.path.exists('/home/fixture/.local/share/jarvis'); print(os.listdir('/home'))",
            ],
            self.root,
            cancel,
        )
        self.assertIn("[]", output)
        with self.assertRaisesRegex(ValueError, "time limit"):
            self.ocr.engine.run(
                ["/usr/bin/python3", "-I", "-c", "import time;time.sleep(10)"],
                self.root,
                cancel,
                timeout=0.2,
            )

    def test_schema_five_backup_restore_retains_previews(self):
        record = self.source()
        with self.db.connect() as c:
            c.execute("DROP VIEW effective_memory_proposals")
            c.execute("DROP TABLE memory_proposal_revisions")
            c.executescript(
                "DROP VIEW project_members; DROP VIEW project_members_direct; DROP TABLE ocr_events; DROP TABLE ocr_pages;"
            )
            c.executescript(
                "CREATE VIEW project_members AS"
                + PROJECT_SCHEMA.split("CREATE VIEW project_members AS")[1]
            )
            original = [tuple(r) for r in c.execute("SELECT * FROM import_records")]
        Database(self.db.path)
        with self.db.connect() as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 7)
            self.assertEqual(
                original, [tuple(r) for r in c.execute("SELECT * FROM import_records")]
            )
        self.assertEqual(len(list((self.root / "backups").glob("schema-5-*.sqlite3"))), 1)
        self.fake_extract(record, last_page=1)
        before = self.ocr.page(self.ocr.pages()["pages"][0]["id"])
        snapshot = self.db.backup(self.root / "snapshot.sqlite3")
        restored = Database.restore(snapshot, self.root / "restored")
        after = OcrService(self.settings, Database(restored)).page(before["id"])
        self.assertEqual(before, after)
        with closing(sqlite3.connect(restored)) as c, c:
            self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_native_pdf_text_force_ocr_and_invalid_files(self):
        if not self.ocr.engine.doctor()["available"]:
            self.skipTest("Native OCR dependencies unavailable")
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        writer = PdfWriter()
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 28 Tf 60 680 Td (CEDAR 7429 PROJECT NOTES) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
        path = self.root / "native.pdf"
        writer.write(path)
        cancel = threading.Event()
        for force, method in [(False, "pdf_text"), (True, "tesseract")]:
            result = self.ocr.engine.extract(
                path, ".pdf", 1, "eng", 3, self.root, cancel, force_ocr=force
            )
            self.assertEqual(result["method"], method)
            self.assertIn("7429", result["text"])
        writer.encrypt("secret")
        protected = self.root / "protected.pdf"
        writer.write(protected)
        with self.assertRaises(ValueError):
            self.ocr.engine.pages(protected, ".pdf", self.root, cancel)
        broken = self.root / "broken.png"
        broken.write_bytes(b"not an image")
        with self.assertRaises(ValueError):
            self.ocr.engine.pages(broken, ".png", self.root, cancel)

    def test_decoder_outputs_reject_symlinks_and_limits(self):
        path = self.root / "output"
        path.symlink_to(self.db.path)
        with self.assertRaises(OSError):
            OcrEngine.read_file(path, 100)
        path.unlink()
        path.write_bytes(b"x" * 101)
        with self.assertRaisesRegex(ValueError, "size limit"):
            OcrEngine.read_file(path, 100)

    def test_pause_after_final_checkpoint_resumes_to_complete(self):
        record = self.source()
        ident = self.fake_extract(record, last_page=1)
        with self.db.connect() as c:
            c.execute("UPDATE background_jobs SET status='paused' WHERE id=?", (ident,))
        self.jobs.control(ident, "resume")
        with patch.object(
            self.ocr.engine, "extract", side_effect=AssertionError("Must not process an extra page")
        ):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "complete")
