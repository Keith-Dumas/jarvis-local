"""Regression checks for cross-feature lifecycle and recovery failures."""

import json
import re
import sqlite3
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import test_ocr
import test_release

from jarvis.background import BackgroundJobs
from jarvis.database import Database
from jarvis.health import snapshot, verify_database
from jarvis.library_backup import backup_library, restore_library
from jarvis.ocr import OcrService
from jarvis.profile import ProfileService
from jarvis.projects import ProjectService
from jarvis.semantic import store_embeddings
from jarvis.streaming import Cancelled
from jarvis.summaries import SummaryService


class LifecycleTests(test_release.Fixture):
    source = test_ocr.OcrTests.source
    enqueue = test_ocr.OcrTests.enqueue
    job = test_ocr.OcrTests.job
    fake_extract = test_ocr.OcrTests.fake_extract

    def setUp(self):
        super().setUp()
        from jarvis.import_service import ImportService

        self.imports = ImportService(self.settings, self.db)
        self.jobs = BackgroundJobs(self.agent)
        self.ocr = self.jobs.ocr

    def test_withdrawal_propagates_and_republication_preserves_history(self):
        record = self.source()
        self.fake_extract(record, last_page=1)
        page = self.ocr.pages()["pages"][0]
        published = self.ocr.review(page["id"], 1, "publish")
        old = published["record_id"]
        projects = ProjectService(self.db)
        project = projects.create("Cedar")
        projects.pin(project, old)
        projects.item(project, "decision", "Cedar decision", old, "Cedar")
        self.imports.store.propose("project", "Cedar", old, "Cedar")
        proposal = self.imports.store.proposals()[0]
        self.imports.store.review(proposal["id"], "approve", proposal["review_token"])
        self.imports.store.propose("pending", "Cedar", old, "Cedar")
        service = SummaryService(self.db, self.retriever, self.provider, self.settings)

        def cited(model, messages, tools=None, cancel=None):
            label = re.search(r"K[0-9a-f]{16}", messages[-1]["content"])[0]
            yield {"message": {"content": f"Cedar project [{label}]."}, "done": True}

        with patch.object(self.provider, "chat_stream", side_effect=cited):
            note = service.generate({"query": "UNIQUEOCR7429"}, threading.Event())
        service.review(note, "saved")
        self.assertTrue(service.recall("Cedar"))
        self.assertTrue(self.db.list_memories(current_only=True))
        self.ocr.review(page["id"], 2, "withdraw")
        self.assertEqual(self.retriever.search("UNIQUEOCR7429", semantic=False), [])
        self.assertEqual(self.db.lexical_search("UNIQUEOCR7429", 10), [])
        self.assertEqual(self.db.list_memories(current_only=True), [])
        self.assertFalse(ProfileService(self.db).snapshot()["facts"][0]["evidence_current"])
        self.assertFalse(projects.get(project)["items"][0]["evidence_current"])
        self.assertEqual(service.recall("Cedar"), [])
        with self.assertRaisesRegex(ValueError, "changed|withdrawn"):
            service.review(note, "saved")
        proposal = self.imports.store.proposals()[0]
        with self.assertRaisesRegex(ValueError, "withdrawn"):
            self.imports.store.review(proposal["id"], "approve", proposal["review_token"])
        corrected = self.ocr.review(page["id"], 3, "publish", "Cedar CORRECTED9517")
        self.assertNotEqual(old, corrected["record_id"])
        self.assertEqual(self.imports.store.record(old)["content"], "Cedar UNIQUEOCR7429")
        self.assertEqual(self.retriever.search("UNIQUEOCR7429", semantic=False), [])
        found = self.retriever.search(
            "CORRECTED9517", filters={"project_id": project}, semantic=False
        )
        self.assertEqual(found[0]["record_id"], corrected["record_id"])
        self.assertEqual(len(self.ocr.page(page["id"])["history"]), 3)
        item = projects.get(project)["items"][0]
        projects.item(
            project,
            item["kind"],
            item["note"],
            old,
            item["quote"],
            item_id=item["id"],
            revision=item["revision"],
            status="archived",
        )
        self.assertEqual(projects.get(project)["items"][0]["status"], "archived")
        # A portable restore retains both citation versions and review history.
        backup = backup_library(self.settings, self.root / "portable")
        restored = Database(restore_library(backup, self.root / "recovered"))
        self.assertEqual(
            self.ocr.page(page["id"]), OcrService(self.settings, restored).page(page["id"])
        )
        self.assertEqual(verify_database(restored, threading.Event())["search_index"], "ok")
        manifest = backup / "manifest.json"
        data = json.loads(manifest.read_text())
        data["originals"] += 1
        manifest.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "manifest"):
            restore_library(backup, self.root / "invalid-restore")
        self.assertFalse((self.root / "invalid-restore").exists())

    def test_verification_detects_search_corruption_and_cancellation(self):
        self.source()
        self.assertEqual(verify_database(self.db, threading.Event())["integrity"], "ok")
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(Cancelled):
            verify_database(self.db, cancel)
        with self.db.connect() as c:
            c.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('delete-all')")
        with self.assertRaises(sqlite3.DatabaseError):
            verify_database(self.db, threading.Event())

    def test_scheduler_fairness_cooldown_and_worker_failure(self):
        a = self.jobs.enqueue("embed", {"query": "Cedar"})
        b = self.jobs.enqueue("summary", {"query": "Cedar"})
        first = self.jobs.next_job()["id"]
        self.jobs._last_step[first] = time.monotonic()
        self.jobs._ready_at[first] = time.monotonic() + 30
        self.assertEqual(self.jobs.next_job()["id"], ({a, b} - {first}).pop())
        with patch.object(self.jobs, "_run", side_effect=RuntimeError("worker failed")):
            self.jobs.run()
        health = snapshot(SimpleNamespace(background=self.jobs))
        self.assertEqual(
            health["worker_error"],
            "The background worker stopped unexpectedly; restart JARVIS to recover it.",
        )
        self.assertFalse(health["worker_running"])
        ident = self.jobs.enqueue("verify", {})
        with self.assertRaisesRegex(ValueError, "already"):
            self.jobs.enqueue("verify", {})
        self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "complete")

    def test_invalid_embeddings_are_atomic_and_disk_full_backup_is_clean(self):
        self.source()
        with self.db.connect() as c:
            rows = [dict(r) for r in c.execute("SELECT id,text FROM chunks LIMIT 1")]
        for vectors in [[[True]], [[1e100]], [[float("nan")]], [[]], [["1"]]]:
            with self.assertRaises(ValueError):
                store_embeddings(self.db, "test", rows, vectors)
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM semantic_vectors").fetchone()[0], 0)
        with patch("jarvis.library_backup.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            with self.assertRaisesRegex(ValueError, "storage"):
                backup_library(self.settings, self.root / "full-disk")
        self.assertFalse((self.root / "full-disk").exists())

    def test_backup_rejects_broken_references(self):
        with self.db.connect() as c:
            c.execute("PRAGMA foreign_keys=OFF")
            c.execute(
                "INSERT INTO chunks(document_id,ordinal,start_line,end_line,text) VALUES(99999,0,1,1,'orphan')"
            )
        with self.assertRaisesRegex(RuntimeError, "reference|foreign"):
            self.db.backup(self.root / "broken.sqlite3")

    def test_upload_interruption_cleans_staging_and_releases_lock(self):
        import io
        from email.message import Message

        from jarvis.import_web import route

        headers = Message()
        headers["Content-Length"] = "10"
        headers["Content-Type"] = "application/octet-stream"
        app = SimpleNamespace(imports=self.imports, upload_lock=threading.Lock())
        handler = SimpleNamespace(
            server=SimpleNamespace(app=app),
            headers=headers,
            path="/api/import-upload?name=notes.txt",
            rfile=io.BytesIO(b"short"),
        )
        with self.assertRaisesRegex(ValueError, "interrupted"):
            route(handler, "POST", "/api/import-upload")
        self.assertFalse(app.upload_lock.locked())
        self.assertEqual(list(self.settings.inbox.glob("upload-*")), [])
        with patch("jarvis.import_web.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            with self.assertRaisesRegex(ValueError, "storage"):
                route(handler, "POST", "/api/import-upload")
        self.assertEqual(list(self.settings.inbox.glob("upload-*")), [])
