"""Learning jobs respect authentication, cancellation and explicit idle preferences."""

import json
import threading
import time
from unittest.mock import patch

import test_release

from jarvis.web import LocalServer, WebApp


class LearningWebTests(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        super().setUp()
        self.app = WebApp(self.agent, "learning-test-token-" * 3)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        super().tearDown()

    def test_selected_model_in_preview_and_idle_settings(self):
        model = "qwen3.5-0.8b"
        preview_status, response, _ = self.request("/api/learning/preview?model=" + model)
        self.assertEqual(preview_status, 200)
        selected = json.loads(response)
        self.assertEqual(selected["model"], model)
        default = json.loads(self.request("/api/learning/preview")[1])
        self.assertNotEqual(selected["digest"], default["digest"])
        self.assertEqual(self.request("/api/learning/preview?model=unexpected")[0], 400)
        qwen4 = json.loads(self.request("/api/learning/preview?model=jarvis-qwen4:latest")[1])
        self.assertEqual(qwen4["model"], "jarvis-qwen4:latest")
        self.assertEqual(qwen4["train_count"], 0)
        self.assertEqual(
            self.request("/api/learning/export-qwen4", {"digest": qwen4["digest"]})[0], 400
        )
        self.assertEqual(
            self.request(
                "/api/learning/train", {"model": qwen4["model"], "digest": qwen4["digest"]}
            )[0],
            400,
        )
        cfg = {"enabled": False, "minimum_new_examples": 8, "model": model}
        self.assertEqual(self.request("/api/learning/idle", cfg)[0], 200)
        self.assertEqual(json.loads(self.request("/api/learning/state")[1])["idle"], cfg)

    def test_comparison_uses_the_adapter_checkpoint(self):
        jobs = self.app.learning
        model = "qwen3.5-0.8b"
        with (
            patch.object(jobs.backend, "adapter_model", return_value=model),
            patch.object(
                jobs.backend, "ask", side_effect=({"answer": "base"}, {"answer": "adapter"})
            ) as ask,
        ):
            self.assertEqual(
                self.request(
                    "/api/learning/compare", {"question": "Test Qwen.", "adapter": "example"}
                )[0],
                202,
            )
            jobs.worker.join(2)
            self.assertEqual(jobs.job["state"], "complete")
            self.assertEqual(ask.call_args_list[0].kwargs["model"], model)
            self.assertTrue(ask.call_args_list[0].kwargs["base"])
            self.assertEqual(ask.call_args_list[1].args[1], "example")

    def test_only_authenticated_user_can_start_and_stop_training(self):
        url = "/api/learning/train"
        body = {"digest": "0" * 64}
        self.assertEqual(self.request(url, body, headers={"Authorization": ""})[0], 403)
        entered = threading.Event()

        def train(digest, *, model, cancel, progress):
            progress({"stage": "training", "done": 1, "total": 2})
            entered.set()
            if not cancel.wait(5):
                raise RuntimeError("Training did not receive stop")
            raise InterruptedError()

        with (
            patch.object(self.app.learning.backend, "train", train),
            patch.object(self.app.learning.backend, "model_available", return_value=True),
        ):
            self.assertEqual(self.request(url, body)[0], 202)
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.request(url, body)[0], 400)
            self.assertEqual(self.request("/api/learning/stop", {})[0], 200)
            self.app.learning.worker.join(2)
            state = json.loads(self.request("/api/learning/state")[1])
            self.assertEqual(state["job"]["state"], "cancelled")

    def test_idle_training_waits_for_new_examples_and_first_manual_run(self):
        jobs = self.app.learning
        digest = "1" * 64
        preview = {
            "digest": digest,
            "count": 6,
            "available": True,
            "pairs": [{"id": f"pair:{i}"} for i in range(6)],
        }
        backend = jobs.backend
        previous = {"digest": "0" * 64, "report": {"training_message_ids": ["old"]}}
        with (
            patch.object(backend, "preview", return_value=preview) as collect,
            patch.object(backend, "model_available", return_value=True),
            patch.object(backend, "status", return_value={"runs": []}) as status,
            patch.object(jobs, "train") as train,
        ):
            jobs.last_active = time.monotonic() - 1000
            jobs.maybe_train()
            collect.assert_not_called()
            jobs.set_preferences(True, 5)
            jobs.last_active = time.monotonic() - 1000
            jobs.maybe_train()
            train.assert_not_called()
            status.return_value = {"runs": [{**previous, "model": "qwen3.5-0.8b"}]}
            jobs.maybe_train()
            train.assert_not_called()
            status.return_value = {"runs": [previous]}
            jobs.maybe_train()
            train.assert_called_once_with(digest, model="lfm3-1.7b", idle=True)
            train.reset_mock()
            status.return_value = {"runs": [{**previous, "digest": digest}]}
            jobs.maybe_train()
            train.assert_not_called()

    def test_cancelled_gpu_disconnect_is_a_stop_not_a_failure(self):
        jobs = self.app.learning
        ready = threading.Event()

        def worker(cancel, progress):
            ready.set()
            cancel.wait(2)
            raise ConnectionResetError("runner was terminated")

        jobs._run("compare", worker)
        self.assertTrue(ready.wait(2))
        jobs.cancel_current()
        jobs.worker.join(3)
        self.assertEqual(jobs.job["state"], "cancelled")
        self.assertNotIn("error", jobs.job)

    def test_qwen_comparison_never_routes_to_training(self):
        jobs = self.app.learning
        payload = {"model": "jarvis-qwen4-abliterated:latest", "digest": "1" * 64}
        with patch.object(jobs, "qwen_trial") as start:
            for case in (None, False, [], {}):
                status, _, _ = self.request(
                    "/api/learning/qwen-compare", {**payload, "question": case}
                )
                self.assertEqual(status, 400)
            self.assertEqual(
                self.request("/api/learning/qwen-trial", payload, headers={"Authorization": ""})[0],
                403,
            )
            start.assert_not_called()

    def test_foreground_chat_interrupts_idle_training(self):
        jobs = self.app.learning
        entered = threading.Event()

        def train(digest, *, model, cancel, progress):
            entered.set()
            if not cancel.wait(5):
                raise RuntimeError("Idle training did not yield to chat")
            raise InterruptedError()

        with (
            patch.object(jobs.backend, "train", train),
            patch.object(jobs.backend, "model_available", return_value=True),
        ):
            jobs.last_active = time.monotonic() - 1000
            jobs.train("0" * 64, idle=True)
            self.assertTrue(entered.wait(2))
            response = self.app.start("Chat should have priority.", None)
            try:
                self.assertIsNotNone(response["id"])
                self.assertEqual(jobs.job["state"], "cancelled")
            finally:
                job = self.app.jobs[response["id"]]
                job.cancel.set()
                job.attached.set()
                job.done.wait(2)
