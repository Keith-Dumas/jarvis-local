import fcntl
import http.client
import json
import re
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

import test_release

from jarvis import model_controls, qwen4
from jarvis.background import BackgroundJobs
from jarvis.database import Database
from jarvis.import_service import ImportService, InboxWatcher
from jarvis.knowledge import filters_sql, neighbors
from jarvis.profile import ProfileService, token
from jarvis.semantic import store_embeddings
from jarvis.summaries import SummaryService
from jarvis.web import LocalServer, WebApp


class ContinuityTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.service = ImportService(self.settings, self.db)
        path = self.root / "instagram_messages.json"
        path.write_text(
            json.dumps(
                {
                    "title": "Cedar project",
                    "thread_path": "cedar-thread",
                    "participants": [{"name": "Robin"}, {"name": "Other"}],
                    "messages": [
                        {
                            "sender_name": "Robin" if i % 2 == 0 else "Other",
                            "timestamp_ms": 1700000000000 + i * 1000,
                            "content": f"Cedar decision {i}: use the local database.",
                        }
                        for i in range(6)
                    ],
                }
            )
        )
        self.service.import_path(path)

    def test_filter_context_and_validation(self):
        found = self.retriever.search(
            "Cedar", filters={"platform": "instagram", "author": "Robin"}, semantic=False
        )
        self.assertEqual(len(found), 3)
        self.assertTrue(all(r["author"] == "Robin" for r in found))
        self.assertEqual(
            self.retriever.search("Cedar", filters={"platform": "github"}, semantic=False), []
        )
        with self.db.connect() as c:
            record = c.execute(
                "SELECT id FROM import_records ORDER BY occurred_at LIMIT 1 OFFSET 3"
            ).fetchone()[0]
        context = neighbors(self.db, record)
        self.assertEqual(len(context), 4)
        self.assertEqual(
            [r["occurred_at"] for r in context], sorted(r["occurred_at"] for r in context)
        )
        self.assertTrue(all(r["thread_id"] == "cedar-thread" for r in context))
        for invalid in [
            {"from_date": "bad"},
            {"from_date": "2026-02-01", "to_date": "2025-01-01"},
            {"platform": 5},
            {"sql": "drop table"},
        ]:
            with self.assertRaises(ValueError):
                filters_sql(invalid)
        self.assertEqual(
            self.retriever.search("Cedar", filters={"to_date": "2020-01-01"}, semantic=False), []
        )

    def test_compact_and_legacy_vectors_without_bulk_loading(self):
        with self.db.connect() as c:
            rows = [dict(r) for r in c.execute("SELECT id,text FROM chunks ORDER BY id")]
        store_embeddings(self.db, "test-embed", rows, [[1.0, 0.0]] * len(rows))
        with patch.object(self.db, "embedded_chunks", side_effect=AssertionError("unbounded load")):
            found = self.retriever.search("different terminology", filters={"author": "Robin"})
        self.assertEqual(len(found), 3)
        self.assertTrue(all(r["match"] == "semantic" for r in found))
        with self.db.connect() as c:
            c.execute("UPDATE chunks SET text=? WHERE id=?", ("Changed source", rows[0]["id"]))
            self.assertIsNone(
                c.execute(
                    "SELECT 1 FROM semantic_vectors WHERE chunk_id=?", (rows[0]["id"],)
                ).fetchone()
            )
        with self.assertRaises(ValueError):
            store_embeddings(self.db, "test-embed", rows, [[float("nan"), 0.0]] * len(rows))

    def test_profile_conflicts_evidence_and_unlink(self):
        service = ProfileService(self.db)
        service.update("project", "Cedar", token(None))
        fact = service.snapshot()["facts"][0]
        service.update("project", "Fir", fact["review_token"])
        with self.assertRaisesRegex(ValueError, "changed"):
            service.update("project", "Stale", fact["review_token"])
        self.service.store.identify("instagram", "Robin")
        service.unlink("instagram", "Robin")
        self.assertEqual(service.snapshot()["identities"], [])
        self.assertEqual(self.db.list_memories()[0]["value"], "Fir")
        self.assertEqual(len(service.snapshot()["history"]), 3)
        fact = service.snapshot()["facts"][0]
        service.update("project", None, fact["review_token"], delete=True)
        self.assertEqual(self.db.list_memories(), [])

    def test_bounded_jobs_pause_resume_and_persistent_progress(self):
        jobs = BackgroundJobs(self.agent)
        ident = jobs.enqueue(
            "embed", {"filters": {"platform": "instagram"}}, {"limit": 3, "batch": 2}
        )
        jobs.control(ident, "pause")
        jobs.step(jobs.list()[0])
        self.assertEqual(self.provider.embedding_calls, 0)
        jobs.control(ident, "resume")
        jobs.step(jobs.list()[0])
        self.assertEqual(jobs.list()[0]["progress"]["completed"], 2)
        jobs = BackgroundJobs(self.agent)
        jobs.step(jobs.list()[0])
        self.assertEqual(jobs.list()[0]["status"], "complete")
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM semantic_vectors").fetchone()[0], 3)
        with self.assertRaises(ValueError):
            jobs.enqueue("embed", {}, {})
        with self.assertRaises(ValueError):
            jobs.enqueue("embed", {"query": "Cedar"}, {"limit": 50001})
        jobs.set_imports_paused(True)
        watcher = InboxWatcher(self.service)
        watcher.paused = jobs.imports_paused
        with patch.object(self.service, "import_path", side_effect=AssertionError("paused")):
            watcher.poll()
        self.assertTrue(BackgroundJobs(self.agent).imports_paused())

    def test_native_only_summary_is_bounded_and_still_requires_review(self):
        self.agent.settings = replace(self.settings, chat_model=qwen4.ABLITERATED_MODEL)
        model_controls.save_token_budget(self.db, 4096, 512, native=True)
        jobs = BackgroundJobs(self.agent)
        scope = {"query": "Cedar", "filters": {"platform": "instagram"}}
        jobs.enqueue("summary", scope)
        job = jobs.next_job()

        def cited(turn, messages):
            self.assertEqual(turn.model, qwen4.ABLITERATED_MODEL)
            self.assertEqual((turn.context, turn.response_tokens), (4096, 512))
            self.assertIsNone(turn.adapter)
            label = re.search(r"K[0-9a-f]{16}", messages[-1]["content"])[0]
            yield {"message": {"content": f"Cedar uses a local database [{label}]."}, "done": True}

        with (
            patch.object(self.provider, "models", side_effect=OSError("offline")) as inventory,
            patch.object(self.provider, "chat_stream") as external,
            patch.object(qwen4.ModelTurn, "chat_stream", cited),
            patch("jarvis.background.release_idle") as release,
        ):
            jobs.step(job)
        release.assert_called_once_with(self.db.path)
        inventory.assert_not_called()
        external.assert_not_called()
        self.assertEqual(jobs.list()[0]["status"], "complete")
        self.assertFalse(jobs.summaries.recall("Cedar"))
        self.assertEqual(jobs.summaries.list("draft")[0]["model"], qwen4.ABLITERATED_MODEL)

    def test_unavailable_selected_native_model_never_forwards_summary(self):
        self.agent.settings = replace(self.settings, auto_route=True)
        model_controls.save_policy(self.db, "qwen4_abliterated")
        jobs = BackgroundJobs(self.agent)
        jobs.enqueue("summary", {"query": "Cedar", "filters": {"platform": "instagram"}})
        with (
            patch.object(qwen4, "assets", return_value=None),
            patch.object(self.provider, "chat_stream") as external,
        ):
            jobs.step(jobs.next_job())
        external.assert_not_called()
        self.assertEqual(jobs.list()[0]["status"], "error")
        self.assertFalse(jobs.summaries.list())

    def test_summary_citations_explicit_save_recall_archive_and_cancel(self):
        service = SummaryService(self.db, self.retriever, self.provider, self.settings)
        scope = {"query": "Cedar", "filters": {"platform": "instagram"}}
        with self.assertRaisesRegex(ValueError, "cited"):
            service.generate(scope, threading.Event())

        def cited(model, messages, tools=None, cancel=None):
            label = re.search(r"K[0-9a-f]{16}", messages[-1]["content"])[0]
            yield {"message": {"content": f"Cedar uses a local database [{label}]."}, "done": True}

        with patch.object(self.provider, "chat_stream", side_effect=cited):
            summary_id = service.generate(scope, threading.Event())
        self.assertEqual(service.recall("Cedar"), [])
        with patch.object(
            self.provider, "chat_stream", side_effect=AssertionError("already generated")
        ):
            self.assertEqual(service.generate(scope, threading.Event(), summary_id), summary_id)
        service.review(summary_id, "saved")
        self.assertEqual(len(service.recall("Cedar")), 1)
        self.assertEqual(self.db.list_memories(), [])
        service.review(summary_id, "archived")
        self.assertEqual(service.recall("Cedar"), [])
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM summaries").fetchone()[0], 1)

    def test_schema_three_upgrade_preserves_all_existing_tables(self):
        with self.db.connect() as c:
            c.execute("DROP VIEW effective_memory_proposals")
            c.execute("DROP TABLE memory_proposal_revisions")
            c.execute("DROP VIEW project_members")
            c.execute("DROP VIEW project_members_direct")
            c.execute("DROP TABLE ocr_events")
            c.execute("DROP TABLE ocr_pages")
            for name in [
                "conversation_projects",
                "project_events",
                "project_items",
                "project_records",
                "project_links",
                "projects",
                "semantic_vectors",
                "background_jobs",
                "app_settings",
                "profile_events",
                "summaries",
            ]:
                c.execute("DROP TABLE " + name)
            for name in ["records_thread_time", "records_repository"]:
                c.execute("DROP INDEX " + name)
            c.execute("DROP TRIGGER semantic_text_changed")
            c.execute("PRAGMA user_version=3")
            before = [tuple(r) for r in c.execute("SELECT * FROM import_records ORDER BY id")]
        Database(self.db.path)
        Database(self.db.path)
        with self.db.connect() as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 7)
            self.assertEqual(
                before, [tuple(r) for r in c.execute("SELECT * FROM import_records ORDER BY id")]
            )
        backup = list((self.root / "backups").glob("schema-3-*.sqlite3"))
        self.assertEqual(len(backup), 1)
        with closing(sqlite3.connect(backup[0])) as c, c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 3)

    def test_worker_defers_to_chat_and_recovers_interrupted_jobs(self):
        jobs = BackgroundJobs(self.agent)
        ident = jobs.enqueue("embed", {"query": "Cedar"}, {"cooldown": 1})
        with open(str(self.db.path) + ".agent.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            jobs.start()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and not jobs.list()[0]["progress"].get("waiting"):
                time.sleep(0.02)
            self.assertEqual(self.provider.embedding_calls, 0)
            self.assertIn("chat", jobs.list()[0]["progress"]["waiting"])
            jobs.stop()
        with self.db.connect() as c:
            c.execute("UPDATE background_jobs SET status='running' WHERE id=?", (ident,))
        recovered = BackgroundJobs(self.agent)
        recovered.start()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and recovered.list()[0]["status"] == "running":
            time.sleep(0.02)
        recovered.stop()
        self.assertEqual(recovered.list()[0]["status"], "paused")
        self.assertEqual(self.provider.embedding_calls, 0)

    def test_embeddings_and_checkpoint_rollback_together(self):
        jobs = BackgroundJobs(self.agent)
        ident = jobs.enqueue("embed", {"query": "Cedar"})
        with self.db.connect() as c:
            rows = [dict(r) for r in c.execute("SELECT id,text FROM chunks LIMIT 1")]
            c.execute(
                "CREATE TRIGGER reject_checkpoint BEFORE UPDATE ON background_jobs BEGIN SELECT RAISE(ABORT,'failed checkpoint'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            store_embeddings(
                self.db, "test-embed", rows, [[1.0, 0.0]], checkpoint=(ident, {"completed": 1})
            )
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM semantic_vectors").fetchone()[0], 0)

    def test_date_offsets_and_inactive_branch_are_filtered(self):
        with self.db.connect() as c:
            records = [r[0] for r in c.execute("SELECT id FROM import_records ORDER BY id")]
            c.execute(
                "UPDATE import_records SET occurred_at=? WHERE id=?",
                ("2026-09-22T01:00:00+03:00", records[0]),
            )
            c.execute(
                "UPDATE import_records SET metadata=? WHERE id=?",
                (json.dumps({"active_branch": False}), records[1]),
            )
        hits = self.retriever.search(
            "Cedar", filters={"from_date": "2026-09-21", "to_date": "2026-09-21"}, semantic=False
        )
        self.assertEqual([r["record_id"] for r in hits], [records[0]])
        self.assertNotIn(
            records[1], [r["record_id"] for r in self.retriever.search("Cedar", semantic=False)]
        )

    def test_summary_rejects_unknown_citations_and_cancellation(self):
        service = SummaryService(self.db, self.retriever, self.provider, self.settings)
        with patch.object(
            self.provider,
            "chat_stream",
            return_value=iter(
                [{"message": {"content": "Invented [K0000000000000000]"}, "done": True}]
            ),
        ):
            with self.assertRaises(ValueError):
                service.generate({"query": "Cedar"}, threading.Event())
        cancel = threading.Event()
        cancel.set()
        with self.assertRaisesRegex(Exception, "cancelled"):
            service.generate({"query": "Cedar"}, cancel)
        self.assertEqual(service.list(), [])


class ContinuityWebTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.agent.settings = replace(self.settings, import_watch=False)
        self.app = WebApp(self.agent, "t" * 40)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        super().tearDown()

    def request(self, path, body=None, auth=True, origin=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "Bearer " + self.app.token
        if origin:
            headers["Origin"] = origin
        conn.request(
            "POST" if body is not None else "GET",
            "/api/continuity/" + path,
            json.dumps(body) if body is not None else None,
            headers,
        )
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        return result

    def test_auth_origin_and_malformed_requests(self):
        self.assertEqual(self.request("state", auth=False)[0], 403)
        self.assertEqual(
            self.request("imports", {"paused": True}, origin="http://evil.test")[0], 403
        )
        self.assertFalse(self.app.background.imports_paused())
        self.assertEqual(
            self.request("search", {"query": "test", "filters": {"injected": "SQL"}})[0], 400
        )
        self.assertEqual(self.request("imports", {"paused": "yes"})[0], 400)
        self.assertEqual(self.request("state")[0], 200)

    def test_profile_compare_and_set_and_persisted_pause(self):
        status, data = self.request("state")
        self.assertEqual(status, 200)
        body = {"key": "editor", "value": "Vim", "review_token": data["new_memory_token"]}
        self.assertEqual(self.request("profile", body)[0], 200)
        self.assertEqual(self.request("profile", body)[0], 400)
        self.assertEqual(self.request("imports", {"paused": True})[0], 200)
        self.assertTrue(self.request("state")[1]["imports_paused"])
