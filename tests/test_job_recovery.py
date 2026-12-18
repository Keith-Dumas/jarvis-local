import json
from unittest.mock import patch

import test_release

from jarvis.background import BackgroundJobs
from jarvis.import_service import ImportService
from jarvis.semantic import store_embeddings


class EmbeddingRecoveryTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        path = self.root / "notes.json"
        path.write_text(json.dumps([{"text": f"Cedar evidence {i}"} for i in range(3)]))
        ImportService(self.settings, self.db).import_path(path)
        self.jobs = BackgroundJobs(self.agent)

    def job(self, ident):
        return next(job for job in self.jobs.list() if job["id"] == ident)

    def vector_count(self):
        with self.db.connect() as connection:
            return connection.execute("SELECT count(*) FROM semantic_vectors").fetchone()[0]

    def test_pause_during_provider_call_discards_uncommitted_batch_and_resumes(self):
        ident = self.jobs.enqueue("embed", {"query": "Cedar"}, {"limit": 3, "batch": 2})

        def paused(model, texts):
            self.jobs.control(ident, "pause")
            return [[1.0, 0.0] for _ in texts]

        with patch.object(self.provider, "embed", side_effect=paused):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "paused")
        self.assertNotIn("cursor", self.job(ident)["progress"])
        self.assertEqual(self.vector_count(), 0)
        self.assertIsNone(self.jobs.active)

        # Resume through a new worker, as after a process restart.
        self.jobs = BackgroundJobs(self.agent)
        self.jobs.control(ident, "resume")
        self.jobs.step(self.job(ident))
        self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "complete")
        self.assertEqual(self.job(ident)["progress"]["completed"], 3)
        self.assertEqual(self.vector_count(), 3)

    def test_cancel_during_final_provider_call_retains_only_completed_batches(self):
        ident = self.jobs.enqueue("embed", {"query": "Cedar"}, {"limit": 3, "batch": 2})
        self.jobs.step(self.job(ident))
        checkpoint = self.job(ident)["progress"]

        def cancelled(model, texts):
            self.jobs.control(ident, "cancel")
            return [[1.0, 0.0] for _ in texts]

        with patch.object(self.provider, "embed", side_effect=cancelled):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "cancelled")
        self.assertEqual(self.job(ident)["progress"], checkpoint)
        self.assertEqual(self.vector_count(), 2)
        self.assertIsNone(self.jobs.active)

    def test_provider_failure_retries_from_last_persisted_checkpoint(self):
        ident = self.jobs.enqueue("embed", {"query": "Cedar"}, {"limit": 3, "batch": 2})
        self.jobs.step(self.job(ident))
        checkpoint = self.job(ident)["progress"]
        with patch.object(self.provider, "embed", side_effect=RuntimeError("fixture failure")):
            self.jobs.step(self.job(ident))
        self.assertEqual(self.job(ident)["status"], "error")
        self.assertEqual(self.job(ident)["progress"], checkpoint)
        self.assertEqual(self.vector_count(), 2)

        self.jobs = BackgroundJobs(self.agent)
        self.jobs.control(ident, "retry")
        with patch.object(self.provider, "embed", wraps=self.provider.embed) as embed:
            self.jobs.step(self.job(ident))
        self.assertEqual(len(embed.call_args.args[1]), 1)
        self.assertEqual(self.job(ident)["status"], "complete")
        self.assertEqual(self.job(ident)["progress"]["completed"], 3)
        self.assertEqual(self.vector_count(), 3)

    def assert_interrupted_before_commit(self, action):
        ident = self.jobs.enqueue("embed", {"query": "Cedar"}, {"limit": 3, "batch": 2})
        self.jobs.step(self.job(ident))
        checkpoint = self.job(ident)["progress"]

        def interrupt(*args, **kwargs):
            # The provider has returned and the worker's event check has passed.
            self.jobs.control(ident, action)
            return store_embeddings(*args, **kwargs)

        with patch("jarvis.background.store_embeddings", side_effect=interrupt):
            self.jobs.step(self.job(ident))
        self.assertEqual(
            self.job(ident)["status"], {"pause": "paused", "cancel": "cancelled"}[action]
        )
        self.assertEqual(self.job(ident)["progress"], checkpoint)
        self.assertEqual(self.vector_count(), 2)
        self.assertIsNone(self.jobs.active)
        if action == "pause":
            self.jobs.control(ident, "resume")
            self.jobs.step(self.job(ident))
            self.assertEqual(self.job(ident)["status"], "complete")
            self.assertEqual(self.job(ident)["progress"]["completed"], 3)
            self.assertEqual(self.vector_count(), 3)

    def test_pause_after_event_check_before_commit_preserves_checkpoint(self):
        self.assert_interrupted_before_commit("pause")

    def test_cancel_after_event_check_before_commit_preserves_checkpoint(self):
        self.assert_interrupted_before_commit("cancel")
