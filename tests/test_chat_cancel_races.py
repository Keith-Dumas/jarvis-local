"""Exercise chat cancellation and runner handoff without a server or model."""

import io
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jarvis import qwen4, warm_runner
from jarvis.approvals import ApprovalBroker
from jarvis.ollama import OllamaClient
from jarvis.streaming import Cancelled
from jarvis.web import Handler, Job, WebApp


class ChatCancelRaces(unittest.TestCase):
    def setUp(self):
        self.job = Job("test-turn", 1)
        self.app = WebApp.__new__(WebApp)
        self.app.approvals = ApprovalBroker()
        self.app.agent = Mock()
        self.app.lock = threading.Lock()
        self.app.active = self.job.id
        self.app.jobs = {self.job.id: self.job}
        h = self.handler = Handler.__new__(Handler)
        h.server = SimpleNamespace(app=self.app)
        h._headers = Mock()
        h.wfile = io.BytesIO()
        h.path = "/api/cancel"
        h._guard = Mock()
        h._body = Mock(return_value={"id": self.job.id})
        h._json = Mock()

    def stop(self):
        self.handler._handle("POST")
        self.handler._json.assert_called_with({"ok": True})

    def run_chat(self):
        self.app._run(self.job, "fixture", None)

    def test_stop_before_stream_attach_releases_worker_and_preserves_error(self):
        waiting = threading.Event()
        wait = self.job.attached.wait

        def ready(timeout):
            waiting.set()
            return wait(timeout)

        with (
            patch.object(self.job.attached, "wait", side_effect=ready),
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            future = pool.submit(self.run_chat)
            try:
                self.assertTrue(waiting.wait(2))
                self.stop()
                self.stop()
                future.result(timeout=2)
            finally:
                self.job.attached.set()
        self.assertTrue(self.job.done.is_set())
        self.assertIsNone(self.app.active)
        self.app.agent.ask.assert_not_called()
        self.handler._events(self.job.id)
        result = json.loads(self.handler.wfile.getvalue())
        self.assertEqual(result, {"type": "error", "error": "Turn cancelled"})

    def test_failed_stream_headers_wake_worker_without_inference(self):
        self.handler._headers.side_effect = BrokenPipeError()
        with self.assertRaises(BrokenPipeError):
            self.handler._events(self.job.id)
        self.assertTrue(self.job.cancel.is_set())
        self.assertTrue(self.job.attached.is_set())
        self.run_chat()
        self.app.agent.ask.assert_not_called()
        self.assertIsNone(self.app.active)

    def test_active_stop_still_reaches_the_provider(self):
        def reply(*args, cancel, **kwargs):
            self.stop()
            if cancel.is_set():
                raise Cancelled("Stopped during generation")
            return "unexpected reply"

        self.app.agent.ask.side_effect = reply
        self.job.attached.set()
        self.run_chat()
        self.assertTrue(self.job.cancel.is_set())
        self.assertEqual(self.job.events.get_nowait()["error"], "Stopped during generation")

    def test_late_stop_on_completed_job_is_a_noop(self):
        self.app.agent.ask.return_value = "fixture reply"
        self.job.attached.set()
        self.run_chat()
        self.stop()
        self.assertFalse(self.job.cancel.is_set())
        self.assertEqual(self.job.events.get_nowait()["type"], "done")

    def runner(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(
            patch.object(warm_runner, "memory_snapshot", return_value={"available_gib": 40})
        )
        self.slot = warm_runner.WarmSlot(root / "fixture.db")
        self.addCleanup(self.slot.drop)
        return SimpleNamespace(
            model="fixture",
            process=SimpleNamespace(poll=lambda: None),
            cpu=False,
            adapter=None,
            context=8192,
            window=8192,
            response_tokens=1024,
            cancel=self.job.cancel,
            resources=Mock(),
        )

    def test_stop_after_park_before_done_does_not_unload_next_turn(self):
        turn = self.runner()
        self.assertTrue(self.slot.park(1, turn))
        self.stop()
        self.assertTrue(self.job.cancel.is_set())
        self.assertFalse(turn.cancel.is_set())
        fresh = threading.Event()
        budget = {"context_tokens": 8192, "response_tokens": 1024}
        self.assertIs(self.slot.take(1, turn.model, budget, fresh), turn)
        self.assertIs(turn.cancel, fresh)
        turn.resources.close.assert_not_called()

    def test_stop_during_lease_setup_does_not_park_a_cancelled_runner(self):
        turn = self.runner()
        open_sidecar = warm_runner._sidecar

        def interrupted(*args, **kwargs):
            self.stop()
            return open_sidecar(*args, **kwargs)

        with patch.object(warm_runner, "_sidecar", side_effect=interrupted):
            self.assertFalse(self.slot.park(1, turn))
        self.assertIsNone(self.slot.snapshot())
        self.assertTrue(turn.cancel.is_set())

    def test_failed_lease_preserves_original_cancellation_owner(self):
        turn = self.runner()
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("unavailable")):
            self.assertFalse(self.slot.park(1, turn))
        self.assertIsNone(self.slot.snapshot())
        self.assertIs(turn.cancel, self.job.cancel)
        self.assertFalse(turn.parked)


class DispatchFailures(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(qwen4, "assets", return_value=True))
        self.enterContext(patch("jarvis.web.qwen4_adapters.current", return_value=(None, None)))
        self.enterContext(patch("jarvis.web.model_controls.read_policy", return_value="classic"))
        self.enterContext(patch("jarvis.web.ProjectService"))
        app = self.app = WebApp.__new__(WebApp)
        app.approvals = ApprovalBroker()
        app.agent = Mock()
        app.agent.settings.database = root / "fixture.db"
        app.agent.ollama = Mock(spec=OllamaClient, timeout=30)
        app.agent.chat_budget.return_value = {"context_tokens": 8192, "response_tokens": 1024}
        app.agent.ask.return_value = "fixture response"
        app.token_budget_defaults = (8192, 16000)
        app.lock = threading.Lock()
        app.team = SimpleNamespace(running=None)
        app.active = app.loading = app.load_error = None
        app.token, app.agent_token = "browser-key-fixture", "agent-key-fixture"
        app.load_cancel = threading.Event()
        app.jobs = {}
        app.learning = Mock()
        app.warm = Mock()
        app.warm.renew.return_value = True
        app.executor = self.enterContext(ThreadPoolExecutor(max_workers=1))

    def settle(self):
        self.app.executor.submit(lambda: None).result(timeout=2)
        self.assertIsNone(self.app.loading)
        self.assertIsNone(self.app.active)

    def test_rejected_preload_is_inert_when_executor_retries_same_model(self):
        # ThreadPoolExecutor may enqueue the work before starting a thread.
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("no thread")):
            with self.assertRaisesRegex(ValueError, "loader unavailable"):
                self.app.load(qwen4.MODEL)
        self.assertIsNone(self.app.loading)
        self.app.load(qwen4.MODEL)
        self.settle()
        self.assertIsNone(self.app.load_error)
        self.app.warm.renew.assert_called_once()

    def test_rejected_chat_preserves_previous_job_and_retry_runs_only_once(self):
        prior = Job("previous", 1)
        prior.done.set()
        self.app.jobs[prior.id] = prior
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("no thread")):
            with self.assertRaisesRegex(ValueError, "worker unavailable"):
                self.app.start("first", 1)
        self.assertIsNone(self.app.active)
        self.assertEqual(self.app.jobs, {prior.id: prior})
        started = self.app.start("second", 1)
        job = self.app.jobs[started["id"]]
        job.attached.set()
        self.settle()
        self.assertTrue(job.done.is_set())
        self.app.agent.ask.assert_called_once()
        self.assertEqual(self.app.agent.ask.call_args.args[0], "second")

    def test_rejected_first_prompt_creates_no_conversation(self):
        with (
            patch.object(threading.Thread, "start", side_effect=RuntimeError("no thread")),
            patch("jarvis.web.ProjectService") as projects,
        ):
            for project in (None, "a" * 32):
                with self.assertRaisesRegex(ValueError, "worker unavailable"):
                    self.app.start("synthetic title", None, project_id=project)
            projects.return_value.new_conversation.assert_not_called()
            self.app.agent.new_conversation.assert_not_called()
        self.settle()
        self.app.agent.ask.assert_not_called()

    def test_failed_creation_cannot_start_an_orphan_turn(self):
        self.app.agent.new_conversation.side_effect = ValueError("temporary failure")
        with self.assertRaisesRegex(ValueError, "temporary failure"):
            self.app.start("synthetic title", None)
        self.settle()
        self.assertEqual(self.app.jobs, {})
        self.app.agent.ask.assert_not_called()

    def test_preload_cancelled_while_queued_never_touches_idle_runner(self):
        release = threading.Event()
        self.app.executor.submit(release.wait, 2)
        self.app.load(qwen4.MODEL)
        self.app.load_cancel.set()
        release.set()
        self.settle()
        self.assertIsNone(self.app.load_error)
        self.app.warm.renew.assert_not_called()
        self.app.warm.drop.assert_not_called()

    def test_failed_close_releases_slot_even_when_cancelled(self):
        self.app.warm.renew.return_value = False
        self.app.warm.park.return_value = False
        for cancel in (False, True):
            with self.subTest(cancel=cancel), patch("jarvis.web.new_qwen_turn") as launch:
                turn = launch.return_value
                turn.parked = False
                turn.resources.close.side_effect = OSError("private path")
                if cancel:
                    turn._grow.side_effect = lambda *_: self.app.load_cancel.set()
                self.app.load(qwen4.MODEL)
                self.settle()
                turn.resources.close.assert_called_once()
                self.assertIn("cleanup", self.app.load_error)
                self.assertNotIn("private path", self.app.load_error)
        self.app.warm.renew.return_value = True
        self.app.load(qwen4.MODEL)
        self.settle()
        self.assertIsNone(self.app.load_error)

    def test_cancelled_idle_drop_failure_keeps_reservation_only_during_cleanup(self):
        observations = []

        def renew(*args, **kwargs):
            self.app.load_cancel.set()
            return True

        def drop():
            observations.append((self.app.lock.locked(), self.app.loading))
            raise OSError("private path")

        self.app.warm.renew.side_effect = renew
        self.app.warm.drop.side_effect = drop
        self.app.load(qwen4.MODEL)
        self.settle()
        self.assertEqual(observations, [(False, qwen4.MODEL)])
        self.assertIn("cleanup", self.app.load_error)
        self.assertNotIn("private path", self.app.load_error)
