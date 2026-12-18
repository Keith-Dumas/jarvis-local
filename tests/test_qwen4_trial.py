"""Exercise the local Qwen trial with fake weights, no GPU and no personal data."""

import fcntl
import json
import os
import select
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_release

from jarvis import learning_web, qwen4, qwen4_compare, qwen4_dataset, qwen4_trial, qwen4_worker
from jarvis.streaming import Cancelled


class QwenTrialTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.model = qwen4.ABLITERATED_MODEL
        self.jobs = learning_web.LearningJobs(
            SimpleNamespace(agent=self.agent, active=None, loading=None)
        )
        self.addCleanup(self.jobs.close)
        self.learner = self.jobs.backend
        self.lab = self.root / "lab"
        self.lab.mkdir(mode=0o700)
        self.enterContext(patch.object(qwen4_trial, "LAB", self.lab))
        self.enterContext(patch.object(qwen4_trial, "installed", return_value=True))
        self.shard = self.root / "input.gguf"
        self.enterContext(patch.object(qwen4, "assets", return_value=("test", self.shard)))
        for name in ["one", "two"]:
            chat = self.db.create_conversation(name)
            turn = self.db.start_turn(chat, {}, [])
            self.db.add_message(chat, "user", "Question " + name, turn_id=turn)
            self.db.add_message(
                chat, "assistant", "Answer " + name, {"rating": "good"}, turn_id=turn
            )
            self.db.finish_turn(turn, "complete")
        self.digest = qwen4_dataset.preview(self.learner, self.model)["digest"]

    def fake(self, args, work, name, env, cancel, progress, *, lock_fd, data=None):
        self.assertEqual(
            os.fstat(lock_fd).st_ino, Path(str(self.db.path) + ".agent.lock").stat().st_ino
        )
        self.assertEqual(env["HF_HUB_OFFLINE"], "1")
        self.assertEqual(env["PYTHONSAFEPATH"], "1")
        if data:
            self.assertEqual(env["PYTHONPATH"], str(self.lab / "unsloth-0.1.931-beta"))
            self.assertEqual(env["TORCHINDUCTOR_COMPILE_THREADS"], "1")
            self.assertEqual(env["MALLOC_ARENA_MAX"], "2")
            self.assertEqual(sorted(row["holdout"] for row in data), [False, True])
            path = args[-2]
            path.mkdir(mode=0o700)
            report = {
                "checkpoint": self.shard.name,
                "steps": 1,
                "duration_s": 1.1,
                "skipped_indices": [],
                "holdout_loss_before": {"0": 2.5},
                "holdout_loss_after": {"0": 2.1},
            }
            (path / "trial.json").write_text(json.dumps(report))
        else:
            self.assertEqual(Path(env["PYTHONPATH"]), args[1].parent)
            self.assertEqual(Path(env["PYTHONPATH"]), self.lab / "llama.cpp-b12977")
            path = args[-1] / "adapter-f16.gguf"
            path.write_bytes(b"adapter fixture")
            path.chmod(0o600)

    def test_matching_dataset_comparison_and_rejection_on_change(self):
        with (
            patch.object(qwen4_trial, "_step", side_effect=self.fake),
            patch.object(qwen4_trial, "check_resources"),
        ):
            with self.assertRaisesRegex(ValueError, "digest"):
                self.jobs.qwen_trial(self.digest, qwen4.MODEL)
            self.jobs.qwen_trial(self.digest, self.model)
            self.jobs.worker.join(5)
            self.assertEqual(self.jobs.job["state"], "complete", self.jobs.job)
            self.assertEqual(self.jobs.job["result"], qwen4_trial.latest(self.model, self.digest))
            self.assertIsNone(qwen4_trial.latest(qwen4.MODEL, self.digest))
        with (
            patch.object(qwen4_compare, "runner"),
            patch.object(
                qwen4_compare,
                "chat",
                return_value={"message": {"content": "Test answer"}, "finish_reason": "stop"},
            ) as chat,
        ):
            self.jobs.qwen_trial(self.digest, self.model, question="Test prompt")
            self.jobs.worker.join(5)
            self.assertEqual(self.jobs.job["state"], "complete", self.jobs.job)
            self.assertEqual([c.args[3] for c in chat.call_args_list], [0, 1])
            self.assertTrue(all(c.args[2] == "Test prompt" for c in chat.call_args_list))
            self.assertNotIn("Question one", str(self.jobs.job))
        result = qwen4_trial.latest(self.model, self.digest)
        (Path(result["directory"]) / "candidate/adapter-f16.gguf").write_bytes(b"stale")
        self.assertIsNone(qwen4_trial.latest(self.model, self.digest))

    def test_new_approval_preserves_previous_trial_until_its_own_source_changes(self):
        with (
            patch.object(qwen4_trial, "_step", side_effect=self.fake),
            patch.object(qwen4_trial, "check_resources"),
        ):
            self.jobs.qwen_trial(self.digest, self.model)
            self.jobs.worker.join(5)
            self.assertEqual(self.jobs.job["state"], "complete")
        chat = self.db.create_conversation("third")
        turn = self.db.start_turn(chat, {}, [])
        self.db.add_message(chat, "user", "Question three", turn_id=turn)
        self.db.add_message(chat, "assistant", "Answer three", {"rating": "good"}, turn_id=turn)
        self.db.finish_turn(turn, "complete")
        current = qwen4_dataset.preview(self.learner, self.model)["digest"]
        self.assertNotEqual(self.digest, current)
        older = qwen4_trial.latest(self.model, current, learner=self.learner)
        self.assertEqual(older["digest"], self.digest)
        with (
            patch.object(qwen4_compare, "runner"),
            patch.object(
                qwen4_compare,
                "chat",
                return_value={"message": {"content": "Trial answer"}, "finish_reason": "stop"},
            ) as compare,
        ):
            self.jobs.qwen_trial(self.digest, self.model, question="Try this")
            self.jobs.worker.join(5)
            self.assertEqual(self.jobs.job["state"], "complete")
            self.assertEqual(compare.call_count, 2)
        with self.db.connect() as db:
            db.execute("UPDATE messages SET metadata='{}' WHERE content='Answer one'")
        self.assertIsNone(qwen4_trial.latest(self.model, current, learner=self.learner))
        with patch.object(qwen4_compare, "runner") as launch:
            self.jobs.qwen_trial(self.digest, self.model, question="Try this")
            self.jobs.worker.join(5)
            self.assertEqual(self.jobs.job["state"], "error")
            launch.assert_not_called()

    def test_no_publication_after_withdrawal(self):
        def change(*args, **kwargs):
            self.fake(*args, **kwargs)
            with self.db.connect() as db:
                db.execute("UPDATE messages SET metadata='{}' WHERE role='assistant'")

        with (
            patch.object(qwen4_trial, "_step", side_effect=change),
            patch.object(qwen4_trial, "check_resources"),
        ):
            self.jobs.qwen_trial(self.digest, self.model)
            self.jobs.worker.join(5)
        self.assertEqual(self.jobs.job["state"], "error")
        self.assertEqual(list(self.lab.rglob("candidate")), [])

    def test_worker_input_off_argv_and_cancellation(self):
        cancel = threading.Event()
        events = []
        with self.learner._model_lock() as fd, patch.object(qwen4_trial, "SCOPE", []):

            def watch(event):
                events.append(event)
                if event.get("total"):
                    cancel.set()

            with self.assertRaises(Cancelled):
                qwen4_trial._step(
                    [
                        sys.executable,
                        "-c",
                        "import sys, time; assert 'test-data' in sys.stdin.read(); "
                        "print('Starting forward pass 1/2', flush=True); time.sleep(3)",
                    ],
                    self.lab,
                    "worker.log",
                    {},
                    cancel,
                    watch,
                    lock_fd=fd,
                    data=["test-data"],
                )
            self.assertEqual(events[-1]["total"], 2)

    @unittest.skipUnless(
        hasattr(os, "pidfd_open")
        and (Path(os.getenv("XDG_RUNTIME_DIR", "/nonexistent")) / "systemd/private").is_socket(),
        "Requires a running systemd user manager",
    )
    def test_real_scope_holds_lock_and_exits_when_parent_dies(self):
        # Only a short-lived synthetic sleeper enters the real training scope.
        sleeper = """
import os, sys, time
from pathlib import Path
from jarvis.qwen4_worker import require_memory_scope
require_memory_scope()
assert os.fstat(int(sys.argv[1])).st_ino == Path("test.lock").stat().st_ino
Path("pid").write_text(str(os.getpid()))
print("Starting forward pass 1/1", flush=True)
time.sleep(12)
"""
        supervisor = """
import fcntl, os, sys, threading
from pathlib import Path
from jarvis.qwen4_trial import _step
work = Path(sys.argv[1])
lock = (work / "test.lock").open("a")
fcntl.flock(lock, fcntl.LOCK_EX)
def watch(event):
    if event.get("total") and not lock.closed:
        lock.close()  # Only the worker holds the lock from here on.
        print("ready", flush=True)
_step([sys.executable, "-c", sys.argv[2], str(lock.fileno())], work, "sleeper.log",
      os.environ, threading.Event(), watch, lock_fd=lock.fileno(), data=["fixture"])
"""
        with subprocess.Popen(
            [sys.executable, "-c", supervisor, self.lab, sleeper], stdout=subprocess.PIPE
        ) as parent:
            try:
                self.assertTrue(select.select([parent.stdout], [], [], 8)[0])
                self.assertEqual(parent.stdout.readline(), b"ready\n")
                pid = int((self.lab / "pid").read_text())
                fd = os.pidfd_open(pid)
                self.addCleanup(os.close, fd)
                exited = select.poll()
                exited.register(fd, select.POLLIN)
                with (self.lab / "test.lock").open("a") as contender:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    parent.kill()
                    parent.wait(timeout=3)
                    self.assertTrue(exited.poll(3000), "Worker survived parent exit")
                    fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                if parent.poll() is None:
                    parent.kill()

    def test_memory_lock_and_resources(self):
        with self.learner._model_lock(), self.assertRaisesRegex(ValueError, "busy"):
            qwen4_trial.run(self.learner, self.model, "reviewed", self.digest)
        with patch.object(qwen4_trial, "memory_snapshot", return_value={"available_gib": 20}):
            with self.assertRaisesRegex(ValueError, "24 GiB"):
                qwen4_trial.check_resources()
        with (
            patch.object(qwen4_trial, "memory_snapshot", return_value={"available_gib": 26}),
            patch.object(qwen4_trial, "gpu_snapshot", return_value={"devices": []}),
        ):
            with self.assertRaisesRegex(ValueError, "5,600"):
                qwen4_trial.check_resources()

    def test_only_answer_tokens_are_targets_and_long_rows_are_skipped(self):
        class Encoder:
            eos_token = "!"

            def __call__(self, text, **kwargs):
                return {"input_ids": list(map(ord, text))}

            def apply_chat_template(self, msgs, **kwargs):
                return msgs[0]["content"]

        pairs = [
            dict(question="input", answer=a, holdout=h)
            for a, h in [("reply", False), ("skip" * 21, False), ("hold", True)]
        ]
        train, validation, used, skipped = qwen4_worker.encode_local(Encoder(), pairs)
        self.assertEqual(used, [0, 2])
        self.assertEqual(skipped, [1])
        self.assertEqual(train[0][1], [-100] * 5 + list(map(ord, "reply!")))
        self.assertEqual(len(validation), 1)
        with self.assertRaisesRegex(ValueError, "64 tokens"):
            qwen4_worker.encode_local(Encoder(), pairs[:2])

    def test_structural_inputs_exclude_names_and_unseen_counts_do_not_overlap(self):
        rows = [
            dict(
                category=label,
                messages=n,
                owner_labels=int(label != "owner_missing"),
                peer_labels=int(label != "owner_only"),
                uncertain=label == "ambiguous",
                thread_id="sensitive",
                peer="sensitive",
            )
            for n in range(2, 15)
            for label in qwen4_trial.LABELS
        ]
        items, counts = qwen4_trial.structure_rows(rows * 2)
        self.assertNotIn("sensitive", str(items))
        self.assertEqual(sum(counts.values()), len(rows) * 2)
        self.assertEqual(len({r["question"] for r in items}), 24)
        self.assertEqual(sum(r["holdout"] for r in items), 8)

    def test_pinned_approval_is_stable_when_a_new_conversation_qualifies(self):
        ids = [p["id"] for p in qwen4_dataset.preview(self.learner, self.model)["pairs"]]
        original = list(ids)

        def change(*args, **kwargs):
            self.fake(*args, **kwargs)
            if not kwargs.get("data"):
                return
            chat = self.db.create_conversation("third chat")
            turn = self.db.start_turn(chat, {}, [])
            self.db.add_message(chat, "user", "New question", turn_id=turn)
            self.db.add_message(chat, "assistant", "New answer", {"rating": "good"}, turn_id=turn)
            self.db.finish_turn(turn, "complete")
            ids.clear()

        with (
            patch.object(qwen4_trial, "_step", side_effect=change),
            patch.object(qwen4_trial, "check_resources"),
        ):
            report = qwen4_trial.run(
                self.learner,
                self.model,
                "reviewed",
                self.digest,
                original_ids=ids,
                progress=lambda _: None,
            )
        current = qwen4_dataset.preview(self.learner, self.model)
        self.assertNotEqual(current["digest"], self.digest)
        meta = json.loads((Path(report["directory"]) / "candidate/provenance.json").read_text())
        self.assertEqual(meta["example_ids"], original)
        self.assertEqual(meta["digest"], self.digest)
        self.assertIsNotNone(
            qwen4_trial.latest(self.model, current["digest"], learner=self.learner)
        )
        with self.db.connect() as c:
            c.execute("UPDATE messages SET metadata='{}' WHERE role='assistant'")
        with patch.object(qwen4_trial, "_step") as step:
            with self.assertRaisesRegex(ValueError, "approval"):
                qwen4_trial.run(
                    self.learner, self.model, "reviewed", self.digest, original_ids=original
                )
            step.assert_not_called()

    def test_style_groups_anonymous_and_isolated_from_nonstyle_examples(self):
        pairs = [
            {
                "group": group,
                "id": kind + ":" + str(i),
                "question": "private request",
                "answer": "private reply",
            }
            for i, (kind, group) in enumerate(
                (
                    ("style", "first"),
                    ("style", "second"),
                    ("style", "first"),
                    ("style", "training"),
                    ("recall", "first"),
                    ("style", "second"),
                )
            )
        ]
        preview = {
            "pairs": pairs,
            "holdout_groups": ["first", "second"],
            "digest": self.digest,
            "train_count": 1,
            "evaluation_count": 5,
        }
        numbers = []
        with (
            patch.object(qwen4_dataset, "preview", return_value=preview),
            patch.object(qwen4_dataset, "trial_fit", return_value=None),
        ):
            _, meta = qwen4_trial.prepare(
                self.learner, self.model, "reviewed", self.digest, style_groups=numbers
            )
        self.assertEqual(numbers, [1, 2, 1, 0, 0, 2])
        report = {
            "steps": 1,
            "duration_s": 1.0,
            "skipped_indices": [5],
            "peak_scope_memory_mib": 23740,
            "holdout_loss_before": {"0": 1.0, "1": 2.0, "2": 3.0, "4": 9.0},
            "holdout_loss_after": {"0": 1.5, "1": 1.0, "2": 2.0, "4": 8.0},
        }
        legacy = qwen4_trial.summary(report, meta)
        self.assertEqual(legacy["style_held_out"], 3)
        self.assertEqual(legacy["style_improved"], 2)
        self.assertEqual(legacy["peak_scope_memory_mib"], 23740)
        self.assertNotIn("style_conversations", legacy)
        report["style_groups"] = numbers
        result = qwen4_trial.summary(report, meta)
        self.assertEqual(result["held_out_improved"], 3)
        self.assertEqual(result["style_before"], 2)
        self.assertEqual(result["style_after"], 1.5)
        self.assertEqual(
            result["style_conversations"],
            [
                {"number": 1, "count": 2, "improved": 1, "before": 2, "after": 1.75},
                {"number": 2, "count": 1, "improved": 1, "before": 2, "after": 1},
            ],
        )
        for private in ("first", '"second"', "private", "style:"):
            self.assertNotIn(private, json.dumps(result))
        for malformed in (
            {"style_groups": [1] * 4},
            {"style_groups": [0] * 6},
            {"holdout_loss_before": {"1": 1.0}},
            {"peak_scope_memory_mib": "private name"},
            {"peak_host_rss_mib": float("inf")},
        ):
            with self.assertRaises(ValueError):
                qwen4_trial.summary({**report, **malformed}, meta)

    def test_setup_memory_release_is_process_local_and_observable(self):
        (self.lab / "memory.current").write_text(str(12000 * 2**20))
        with patch.object(qwen4_worker.ctypes, "CDLL", side_effect=OSError):
            stats = qwen4_worker._release_setup_memory(self.lab)
        self.assertGreaterEqual(stats["setup_rss_released_mib"], 0)
        self.assertEqual(stats["scope_after_setup_mib"], 12000)
