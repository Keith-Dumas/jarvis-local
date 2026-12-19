"""Synthetic coverage for the CLI, scoped jobs and legacy vector reader."""

import json
from dataclasses import replace
from unittest.mock import Mock, patch

import test_imports
import test_release

from jarvis.background import BackgroundJobs
from jarvis.import_service import ImportService
from jarvis.ollama import _CPU_EMBEDDINGS
from jarvis.semantic import pending_embeddings


class SharedEmbeddingTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.service = ImportService(self.settings, self.db)
        self.jobs = BackgroundJobs(self.agent)

    def load(self, count=12, extra=None):
        data = [
            test_imports.export_message(f"Fictional cedar row {i}", ident=f"user-{i}")
            for i in range(count)
        ]
        path = self.root / "conversations.json"
        path.write_text(json.dumps(data + (extra or [])))
        self.assertEqual(self.service.import_path(path)["status"], "complete")

    def run_job(self, limit=50):
        job = self.jobs.enqueue(
            "embed", {"filters": {"platform": "chatgpt"}}, {"limit": limit, "batch": 16}
        )
        for _ in range(6):
            task = next(item for item in self.jobs.list() if item["id"] == job)
            if task["status"] == "complete":
                return task["progress"].get("completed", 0)
            self.jobs.step(task)
        self.fail("Scoped indexing did not complete")

    def test_both_directions_and_more_than_one_page(self):
        self.load()
        self.assertEqual(self.run_job(), 12)
        with patch("jarvis.import_service.release_idle") as release:
            self.assertEqual(self.service.embed(self.provider)["embedded_chunks"], 0)
            release.assert_not_called()
        self.load(42)
        self.assertEqual(self.service.embed(self.provider)["embedded_chunks"], 30)
        with patch("jarvis.background.release_idle") as release:
            self.assertEqual(self.run_job(), 0)
            release.assert_not_called()
        self.assertEqual(self.provider.embedding_calls, 3)
        self.assertEqual(len(self.db.embedded_chunks("test-embed")), 42)
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT count(embedding) FROM chunks").fetchone()[0], 0)
        changed = ImportService(replace(self.settings, embed_model="other"), self.db)
        self.assertEqual(changed.embed(self.provider)["embedded_chunks"], 42)
        self.assertEqual(len(self.db.embedded_chunks("test-embed")), 42)

    def test_legacy_rows_and_ineligible_evidence(self):
        active = test_imports.export_message("visible evidence", ident="active")
        active["mapping"]["other"] = test_imports.export_message("inactive", ident="other")[
            "mapping"
        ]["other"]
        self.load(2, [active])
        with self.db.connect() as c:
            c.execute(
                "UPDATE chunks SET embedding='[0,1]',embedding_model='test-embed' WHERE text LIKE '%cedar row 0%'"
            )
            c.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',1) WHERE native_id='user-1'"
            )
        with patch.object(self.provider, "embed", wraps=self.provider.embed) as requested:
            self.assertEqual(self.service.embed(self.provider)["embedded_chunks"], 1)
            self.assertIn("visible evidence", requested.call_args.args[1][0])
            self.assertEqual(self.run_job(), 0)
            requested.assert_called_once()
        rows = self.db.embedded_chunks("test-embed")
        self.assertCountEqual([r["embedding"] for r in rows], [[1, 0], [0, 1]])
        self.assertTrue(all(self.db.embeddings_complete(r["path"], "test-embed") for r in rows))

    def test_withdraw_while_generating_and_reject_bad_batch(self):
        self.load(2)

        def changed(model, texts):
            with self.db.connect() as c:
                c.execute(
                    "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',1) WHERE native_id='user-1'"
                )
            return [[1, 0]] * len(texts)

        with (
            patch.object(self.provider, "embed", return_value=[[1, 0], [True, 0]]),
            self.assertRaises(ValueError),
        ):
            self.service.embed(self.provider)
        self.assertEqual(self.db.embedded_chunks("test-embed"), [])
        with patch.object(self.provider, "embed", side_effect=changed):
            self.assertEqual(self.run_job(limit=2), 1)
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM semantic_vectors").fetchone()[0], 1)

    def test_private_directory_added_during_inference_prevents_publication_and_retry(self):
        self.load(1)

        def exclude(model, texts):
            with self.db.connect() as c:
                c.execute("UPDATE record_origins SET member='private/messages.json'")
                c.execute(
                    "INSERT INTO app_settings VALUES('private_archive_prefixes',?)",
                    (json.dumps(["private/"]),),
                )
            return [[1, 0]] * len(texts)

        with patch.object(self.provider, "embed", side_effect=exclude) as provider:
            self.assertEqual(self.service.embed(self.provider)["embedded_chunks"], 0)
            self.assertEqual(self.run_job(), 0)
            provider.assert_called_once()
        self.assertEqual(self.db.embedded_chunks("test-embed"), [])

    def test_large_scope_cursor_and_warm_model(self):
        self.load(540)
        scope = {"filters": {"platform": "chatgpt"}}
        first = pending_embeddings(self.db, "test-embed", 0, 16, scope=scope)
        page = pending_embeddings(self.db, "test-embed", first[-1]["id"], 16, scope=scope)
        self.assertEqual(len(page), 16)
        self.assertGreater(page[0]["id"], first[-1]["id"])
        self.agent.warm = Mock()

        def cpu(model, texts):
            self.assertTrue(_CPU_EMBEDDINGS.get())
            return [[1.0]] * len(texts)

        with (
            patch.object(self.provider, "embed", side_effect=cpu),
            patch("jarvis.background.release_idle") as release,
        ):
            self.assertEqual(self.run_job(limit=8), 8)
            release.assert_not_called()
        self.assertFalse(_CPU_EMBEDDINGS.get())
