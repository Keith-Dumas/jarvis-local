"""Offline tests for text-app jobs sharing the studio slot and model lease."""

import json
import threading
import time
from unittest.mock import patch

from test_qwen_warm import WarmWebFixture

from jarvis import agents


class AppModelTests(WarmWebFixture):
    local = dict(device="local", revision="")
    peer = dict(device="second", revision="2" * 64)
    worker = dict(id="second", kind="ssh", revision="2" * 64, enabled=True, online=True, busy=False)

    def setUp(self):
        super().setUp()
        self.studio = self.app.prompt_studio

    def wait(self, ticket):
        until = time.monotonic() + 6
        while time.monotonic() < until:
            result = self.api("prompt-studio/status", ticket)
            if result["status"] != "running":
                self.assertIsNone(self.app.active)
                return result
            time.sleep(0.02)
        self.fail("Model job did not release its slot")

    def parser(self, *results):
        return self.enterContext(patch("jarvis.ai_apps.parse_design", side_effect=results))

    def test_two_local_runs_reuse_weights_without_sharing_prompts_or_tools(self):
        # The miniature runner has no erase route. Emulate a successful slot reset.
        reset = self.enterContext(
            patch.object(agents.qwen4.ModelTurn, "clear_prompt", return_value=True)
        )
        launch = self.launch()
        for task in ("Older task for a different app", "Suggest an oak tree title"):
            ticket = self.studio.start_app(task=task, **self.local)
            result = self.wait(ticket)
            self.assertEqual(set(result), {"status", "answer", "seconds", "tokens_per_second"})
            self.assertEqual(result["status"], "done")
            self.assertEqual(result["answer"], "Cedar")
            self.assertEqual(self.ready()["name"], agents.MODEL)
            incoming = json.loads((self.root / "incoming.json").read_text())
            self.assertEqual(incoming["max_tokens"], 2048)
            self.assertEqual(incoming["model"], agents.MODEL)
            self.assertFalse(incoming.get("tools"))
            system, message = incoming["messages"]
            self.assertIn("Return only the requested answer for this text app.", system["content"])
            self.assertEqual(message, {"role": "user", "content": task})
        reset.assert_called_once()
        self.assertEqual(
            (self.root / "request-launches.txt").read_text().splitlines(), [launch["address"]] * 2
        )
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM messages").fetchone()[0], 0)
        self.assertEqual(list(self.workspace.iterdir()), [])

    def test_invalid_design_retried_once_with_same_deadline_and_no_echo(self):
        spec = {"name": "Example", "description": "Parsed spec"}
        parser = self.parser(ValueError("sensitive detail"), spec)
        with patch.object(agents, "coordinator") as local:
            ask = local.return_value.__enter__.return_value
            ask.side_effect = [
                {"answer": "private invalid draft"},
                {"answer": "corrected JSON", "tokens_per_second": 17.5},
            ]
            start = time.monotonic()
            result = self.wait(self.studio.start_app(task="Design test", design=True, **self.local))
        self.assertEqual(set(result), {"status", "spec", "seconds", "tokens_per_second"})
        self.assertEqual(result["spec"], spec)
        self.assertEqual(result["tokens_per_second"], 17.5)
        self.assertEqual(result["status"], "done")
        local.assert_called_once()
        self.assertTrue(local.call_args.kwargs["park"])
        first, retry = ask.call_args_list
        self.assertEqual(first.kwargs, retry.kwargs)
        self.assertTrue(first.kwargs["draft"])
        self.assertEqual(first.kwargs["limit"], 2048)
        self.assertAlmostEqual(first.kwargs["deadline"] - start, 210, delta=3)
        self.assertIn("JSON object", first.kwargs["guide"])
        self.assertEqual(first.args[0], "Design test")
        self.assertIn("Fix the schema", retry.args[0])
        self.assertNotIn("private invalid draft", retry.args[0])
        self.assertEqual(
            [c.args[0] for c in parser.call_args_list], ["private invalid draft", "corrected JSON"]
        )

    def test_repeat_failure_and_malformed_run_never_return_model_text(self):
        self.parser(ValueError("secret detail"), ValueError("secret detail"))
        with patch.object(agents, "coordinator") as local:
            ask = local.return_value.__enter__.return_value
            ask.return_value = {"answer": "sensitive"}
            failed = self.wait(self.studio.start_app(task="Design", design=True, **self.local))
            self.assertEqual(failed["status"], "error")
            self.assertIn("app design", failed["message"])
            self.assertNotIn("secret", failed["message"])
            self.assertNotIn("sensitive", failed["message"])
            self.assertEqual(ask.call_count, 2)
            for bad in ({"answer": "partial", "partial": True}, {"answer": "<tool_call>foo"}):
                ask.reset_mock()
                ask.return_value = bad
                result = self.wait(self.studio.start_app(task="Test", **self.local))
                ask.assert_called_once()
                self.assertEqual(result["status"], "error")
                self.assertNotIn("answer", result)

    def test_reject_remote_design_or_unknown_device_before_sending_text(self):
        with (
            patch.object(self.app.team.registry, "describe", return_value=[self.worker]) as desc,
            patch.object(self.app.team.registry, "ask") as ask,
            patch.object(agents, "coordinator") as local,
        ):
            with self.assertRaises(ValueError):
                self.studio.start_app(task="test", design=True, **self.peer)
            desc.assert_not_called()
            for options in (
                {**self.local, "revision": "not-empty"},
                {**self.local, "design": 1},
                {**self.peer, "revision": "expired"},
                {**self.peer, "device": "other"},
            ):
                with self.assertRaises(ValueError):
                    self.studio.start_app(task="test", **options)
            for task in ("", "\0", "t" * 32001):
                with self.assertRaises(ValueError):
                    self.studio.start_app(task=task, **self.local)
            ask.assert_not_called()
            local.assert_not_called()
            self.assertIsNone(self.app.active)

    def test_remote_uses_pinned_worker_and_caps_legacy_reply(self):
        with (
            patch.object(self.app.team.registry, "describe") as desc,
            patch.object(self.app.team.registry, "ask", return_value={"answer": "Done"}) as ask,
            patch.object(agents, "coordinator") as local,
        ):
            for extra, limit in (({}, 1536), ({"draft_tokens": 8192}, 2048)):
                desc.return_value = [{**self.worker, **extra}]
                result = self.wait(self.studio.start_app(task="Only this task", **self.peer))
                self.assertEqual(result["answer"], "Done")
                self.assertEqual(ask.call_args.args[:2], ("second", "Only this task"))
                self.assertEqual(ask.call_args.kwargs["expected_revision"], self.peer["revision"])
                self.assertEqual(ask.call_args.kwargs["limit"], limit)
            local.assert_not_called()

    def test_remote_revocation_cannot_be_undone_by_resume(self):
        started = threading.Event()

        def delayed(_, task, stop, **kwargs):
            started.set()
            for _ in range(100):
                if stop.is_set():
                    break
                time.sleep(0.02)
            return {"answer": "stale"}

        with (
            patch.object(self.app.team.registry, "describe", return_value=[self.worker]),
            patch.object(self.app.team.registry, "ask", side_effect=delayed),
        ):
            ticket = self.studio.start_app(task="Test", **self.peer)
            self.assertTrue(started.wait(1))
            self.app.team.pause_remote(True)
            self.app.team.pause_remote(False)
            self.assertEqual(self.wait(ticket), {"status": "cancelled"})

    def test_shared_slot_cancellation_prevents_design_retry_and_discards_late_output(self):
        started, release = threading.Event(), threading.Event()
        self.parser(ValueError("invalid"))

        def slow(*args, **kwargs):
            started.set()
            release.wait(3)
            return {"answer": "late reply"}

        with patch.object(agents, "coordinator") as local:
            ask = local.return_value.__enter__.return_value
            ask.side_effect = slow
            ticket = self.studio.start_app(task="test", design=True, **self.local)
            try:
                self.assertTrue(started.wait(1))
                self.api("prompt-studio/cancel", {"id": "other"}, 400)
                self.api(
                    "prompt-studio/start",
                    dict(idea="Tree", mode="image", model="anima", **self.local),
                    400,
                )
                with self.assertRaises(ValueError):
                    self.studio.start_app(task="second", **self.local)
                self.assertEqual(self.api("prompt-studio/cancel", ticket), {"status": "cancelled"})
            finally:
                release.set()
            self.assertEqual(self.wait(ticket), {"status": "cancelled"})
            ask.assert_called_once()

    def test_no_job_during_loading_or_pending_approval(self):
        for obj, field, value in (
            (self.app, "loading", agents.MODEL),
            (self.app.approvals, "pending", {"still waiting": True}),
            (self.app.team, "running", {"id": "other"}),
        ):
            with patch.object(obj, field, value), self.assertRaises(ValueError):
                self.studio.start_app(task="Test", **self.local)
        self.assertIsNone(self.app.active)

    def test_failed_submission_cannot_run_later(self):
        queued = []

        def reject(fn, *args):
            queued.append((fn, args))
            raise RuntimeError("worker failed to start")

        with patch.object(self.app.executor, "submit", side_effect=reject):
            with self.assertRaisesRegex(ValueError, "unavailable"):
                self.studio.start_app(task="Dropped task", **self.local)
        self.assertIsNone(self.app.active)
        self.assertIsNone(self.studio.ident)
        fn, args = queued.pop()
        with patch.object(agents, "coordinator") as local:
            fn(*args)
            local.assert_not_called()
