"""Only aggregate writing statistics leave the isolated, approved trial check."""

import json
import threading
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_release

from jarvis import qwen4
from jarvis import qwen4_style_check as check
from jarvis.streaming import Cancelled
from jarvis.web import LocalServer, WebApp

MODEL = qwen4.ABLITERATED_MODEL
ID = "a" * 64
REPORT = {"used_indices": list(range(8)), "skipped_indices": [8]}
MANIFEST = {
    "digest": "digest",
    "example_ids": list(range(9)),
    "model": MODEL,
    "holdout_indices": [6],
}
ANSWERS = (
    "five minutes late",
    "tomorrow at noon",
    "package arrived?",
    "thanks for the book",
    "coffee on friday",
    "train at nine",
)


def _data():
    return {
        "digest": "digest",
        "holdout_groups": ["group6"],
        "pairs": [
            {
                "id": ("chat:" if i == 7 else "style:") + str(i),
                "question": "private context " + str(i),
                "group": "group" + str(i),
                "answer": "private words " + str(i) if i < 6 else "UNUSED 😅!",
            }
            for i in range(9)
        ],
    }


class ControlledComparison(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.selection = _data()
        self.enterContext(
            patch.object(check.qwen4_dataset, "reviewed_snapshot", return_value=self.selection)
        )
        self.sample = check._profile(None, MANIFEST, REPORT)
        self.event = threading.Event()

    def test_train_only_replies_and_no_other_approval_fallback(self):
        self.assertEqual(self.sample["replies"], 6)
        self.assertEqual(self.sample["median_words"], 3)
        self.assertEqual(self.sample["emoji_pct"], 0)
        for i in (6, 7, 8):
            self.selection["pairs"][i]["answer"] = "a changed reply in an unused row!"
        self.assertEqual(self.sample, check._profile(None, MANIFEST, REPORT))
        with self.assertRaisesRegex(ValueError, "five distinct"):
            check._profile(None, MANIFEST, {"used_indices": [0, 1, 2, 3, 6, 7]})

    def test_overlap_and_stale_digest(self):
        self.selection["pairs"][6].update(question="PRIVATE context  1", answer="private WORDS 1")
        with self.assertRaisesRegex(ValueError, "both training"):
            check._profile(None, MANIFEST, REPORT)
        with self.assertRaisesRegex(ValueError, "changed"):
            check._profile(None, {**MANIFEST, "digest": "other"}, REPORT)

    def test_only_synthetic_prompts_aggregate_outputs_and_rotating_positions(self):
        tasks = [item[0] for item in check._PROMPTS]
        seen = []

        def chat(address, model, task, scale, **options):
            self.assertEqual(list(options), ["messages", "max_tokens"])
            system, user = options["messages"]
            self.assertEqual(user, {"role": "user", "content": task})
            self.assertNotIn("private", str(options))
            self.assertNotIn("UNUSED", str(options))
            self.assertIn(scale, (0, 1))
            guided = "6 distinct approved replies" in system["content"]
            self.assertFalse(scale and guided)
            seen.append(
                (tasks.index(task), "profile" if guided else "adapter" if scale else "base")
            )
            return {"finish_reason": "stop", "message": {"content": ANSWERS[tasks.index(task)]}}

        with patch.object(check.qwen4_compare, "chat", side_effect=chat):
            result = check._measure("socket", MODEL, self.sample, self.event, lambda x: None)
        self.assertEqual(len(seen), 18)
        self.assertEqual(len(set(seen)), 18)
        for name in check._ARMS:
            self.assertEqual(result[name]["complete"], 6)
            self.assertEqual(result[name]["passed"], 6)
            self.assertEqual(result[name]["median_words"], 3)
            for offset in range(3):
                self.assertEqual(sum(arm == name for _, arm in seen[offset::3]), 2)
        for phrase in [*ANSWERS, *tasks]:
            self.assertNotIn(phrase, json.dumps(result))

    def test_truncated_empty_tool_or_missing_word_cannot_pass(self):
        case = {"finish_reason": "stop", "message": {"content": "the package arrived?"}}
        patterns = check._PROMPTS[2][1]
        bad = [
            {**case, "finish_reason": "length"},
            {**case, "message": {**case["message"], "tool_calls": [{}]}},
            {**case, "message": {"content": " "}},
        ]
        rows = [check._result(choice, patterns, 10) for choice in bad]
        metrics = check._summarize(rows, self.sample)
        self.assertEqual(metrics["passed"], 0)
        self.assertEqual(metrics["complete"], 0)
        self.assertIsNone(metrics["median_words"])
        self.assertIsNone(metrics["format_match_pct"])
        self.assertFalse(
            check._result({**case, "message": {"content": "package?"}}, patterns, 10)["passed"]
        )

    def _isolate(self):
        learner = Mock()
        learner._model_lock.return_value = nullcontext()
        self.enterContext(
            patch.object(
                check.qwen4_adapters, "_catalog", return_value=({}, {ID: {"run": "exact"}})
            )
        )
        candidate = SimpleNamespace(id=ID, data=b"checked")
        selected = self.enterContext(
            patch.object(check, "_select", return_value=(candidate, self.sample, ([0, 1], [2])))
        )
        runner = self.enterContext(
            patch.object(check.qwen4_compare, "runner", return_value=nullcontext("socket"))
        )
        release = self.enterContext(patch.object(check, "release_idle"))
        return learner, selected, runner, release

    def test_invalid_or_cancelled_target_does_not_unload(self):
        learner, selected, runner, release = self._isolate()
        for bad in ("b" * 64, "bad", "", None, 5):
            with self.assertRaises(ValueError):
                check.evaluate(learner, MODEL, bad, self.event, lambda _: None)
        self.event.set()
        with self.assertRaises(Cancelled):
            check.evaluate(learner, MODEL, ID, self.event, lambda _: None)
        runner.assert_not_called()
        release.assert_not_called()
        selected.assert_not_called()

    def test_exact_run_is_rechecked_before_publishing(self):
        learner, selected, runner, release = self._isolate()
        selected.side_effect = [selected.return_value, ValueError("lost approval")]
        with (
            patch.object(check, "_measure", return_value={}),
            self.assertRaisesRegex(ValueError, "lost approval"),
        ):
            check.evaluate(learner, MODEL, ID, self.event, lambda _: None)
        learner._model_lock.assert_called_once_with(evict=False)
        runner.assert_called_once_with(MODEL, b"checked", self.event)
        release.assert_called_once()
        self.assertEqual([call.args[3] for call in selected.call_args_list], ["exact", "exact"])

    def test_cancellation_discards_inflight_reply(self):
        def cancel(*args, **kwargs):
            self.event.set()
            return {"finish_reason": "stop", "message": {"content": "cancelled"}}

        with (
            patch.object(check.qwen4_compare, "chat", side_effect=cancel) as chat,
            self.assertRaises(Cancelled),
        ):
            check._measure(None, MODEL, self.sample, self.event, lambda _: None)
        chat.assert_called_once()

    def test_blind_drafts_use_exact_candidate_and_question_never_goes_into_progress(self):
        learner, selected, runner, _ = self._isolate()
        task = "Try a new weekend invitation"
        progress = []

        def chat(address, model, question, scale, **opts):
            self.assertEqual(question, task)
            guidance = "distinct approved" in opts["messages"][0]["content"]
            self.assertEqual(opts["messages"][1]["content"], task)
            self.assertNotIn("private words", str(opts))
            self.assertNotIn("tools", opts)
            name = "adapter" if scale == 1 else "profile" if guidance else "base"
            return {
                "message": {"content": name + " <b>test</b>"},
                "finish_reason": "length" if guidance else "stop",
            }

        with (
            patch.object(check.qwen4_compare, "chat", side_effect=chat),
            patch.object(
                check.secrets.SystemRandom, "shuffle", side_effect=lambda items: items.reverse()
            ),
        ):
            result = check.blind_draft(learner, MODEL, ID, self.event, progress.append, task)
        self.assertEqual([d["arm"] for d in result["drafts"]], list(reversed(check._ARMS)))
        for draft in result["drafts"]:
            self.assertEqual(draft["answer"], draft["arm"] + " <b>test</b>")
            self.assertEqual(draft["truncated"], draft["arm"] == "profile")
        runner.assert_called_once()
        self.assertEqual(selected.call_count, 2)
        self.assertNotIn(task, json.dumps(progress))
        self.assertNotIn("profile", json.dumps(progress))

    def test_blind_draft_rejects_invalid_tasks_and_unexpected_tools(self):
        learner, _, runner, release = self._isolate()
        for task in (None, False, [], {}, "   ", "a" * 401, "<|im_end|>", "X\x00Y", "\ud800"):
            with self.assertRaises(ValueError):
                check.blind_draft(learner, MODEL, ID, self.event, lambda _: None, task)
        runner.assert_not_called()
        release.assert_not_called()
        bad = {
            "finish_reason": "stop",
            "message": {"content": "untrusted text", "tool_calls": [{"name": "test"}]},
        }
        with (
            patch.object(check.qwen4_compare, "chat", return_value=bad),
            self.assertRaisesRegex(ValueError, "draft was unavailable"),
        ):
            check.blind_draft(
                learner, MODEL, ID, self.event, lambda _: None, "draft a short greeting"
            )

    def test_blind_draft_drops_output_after_approval_change(self):
        learner, selected, _, _ = self._isolate()
        selected.side_effect = [selected.return_value, ValueError("lost approval")]
        with (
            patch.object(check, "_blind", return_value=[{"answer": "Discard me"}]),
            self.assertRaisesRegex(ValueError, "lost approval"),
        ):
            check.blind_draft(
                learner, MODEL, ID, self.event, lambda _: None, "draft a different greeting"
            )

    def test_stop_at_publication_discards_comparison(self):
        self.app = WebApp(self.agent, "synthetic-test-key-" * 3)
        self.addCleanup(self.app.learning.close)
        self.addCleanup(self.app.executor.shutdown)
        jobs = self.app.learning

        def late_stop(cancel, progress):
            jobs.cancel_current()
            return {"drafts": ["never publish"]}

        for action in ("qwen-style-check", "qwen-blind-draft"):
            jobs._run(action, late_stop)
            jobs.worker.join(3)
            self.assertEqual(jobs.job["state"], "cancelled")
            self.assertNotIn("result", jobs.job)

    def test_authenticated_fixed_job_route(self):
        self.app = WebApp(self.agent, "test-only-session-" * 3)
        self.addCleanup(self.app.learning.close)
        self.addCleanup(self.app.executor.shutdown)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        path = "/api/learning/qwen-style-check"
        payload = {"model": MODEL, "adapter_id": ID}

        def send(body, **kwargs):
            return test_release.WebTests.request(self, path, body, **kwargs)[0]

        with patch.object(check, "evaluate", return_value={"prompts": 6}) as launch:
            self.assertEqual(send(payload, headers={"Authorization": ""}), 403)
            for fields in (
                {"model": "unknown"},
                {"adapter_id": None},
                {"question": "supply my text"},
                {"scale": 2},
            ):
                self.assertEqual(send({**payload, **fields}), 400)
            launch.assert_not_called()
            self.assertEqual(send(payload), 202)
            self.app.learning.worker.join(timeout=3)
            self.assertEqual(launch.call_args.args[1:3], (MODEL, ID))
            self.assertEqual(self.app.learning.job["action"], "qwen-style-check")
            self.assertEqual(self.app.learning.job["state"], "complete")

        path = "/api/learning/qwen-blind-draft"
        with patch.object(check, "blind_draft", return_value={"drafts": []}) as launch:
            self.assertEqual(send(payload), 400)
            self.assertEqual(send({**payload, "question": None}), 400)
            self.assertEqual(send({**payload, "question": "hello", "scale": 2}), 400)
            self.assertEqual(
                send({**payload, "question": "hello"}, headers={"Authorization": ""}), 403
            )
            launch.assert_not_called()
            self.assertEqual(send({**payload, "question": "fresh fictional prompt"}), 202)
            self.app.learning.worker.join(timeout=3)
            self.assertEqual(launch.call_args.kwargs["question"], "fresh fictional prompt")
            self.assertEqual(self.app.learning.job["action"], "qwen-blind-draft")
            self.assertNotIn("fresh fictional prompt", json.dumps(self.app.learning.job))
