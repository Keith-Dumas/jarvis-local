import fcntl
import hashlib
import json
import os
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import test_release

from jarvis import qwen4_dataset
from jarvis.cli import build_parser
from jarvis.personal_learning import ADAPTER_FILES, PersonalLearning
from jarvis.streaming import Cancelled
from jarvis.training_models import DEFAULT_TRAINING_MODEL, TRAINING_MODELS


class PersonalLearningTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.learner = PersonalLearning(self.settings, self.db)

    def example(self, label, *, rating="good", status="complete", source=False, tool=False):
        chat = self.db.create_conversation(label)
        turn = self.db.start_turn(chat, {}, [{"source_id": "test"}] if source else [])
        self.db.add_message(chat, "user", f"Question {label}", turn_id=turn)
        if tool:
            self.db.add_message(chat, "tool", "Test output", turn_id=turn)
        self.db.add_message(chat, "assistant", f"Answer {label}", {"rating": rating}, turn_id=turn)
        self.db.finish_turn(turn, status)
        message = self.db.transcript(chat)["messages"][-1]["id"]
        return chat, message

    def test_preview_excludes_unrated_partial_tool_and_sourced_turns(self):
        _, good = self.example("good")
        self.example("unrated", rating=None)
        self.example("bad", rating="bad")
        self.example("partial", status="cancelled")
        self.example("sourced", source=True)
        self.example("tool", tool=True)
        self.example("with synthetic api_key: fake_example_value")
        self.example("good")  # Same question/answer text is used only once.
        initial = self.learner.preview()
        self.assertEqual(initial["count"], 1)
        self.assertEqual(initial["counts"], {"chat": 1, "source": 0})
        self.db.rate_response(int(initial["pairs"][0]["id"].split(":")[1]), None)
        new_selection = self.learner.preview()
        self.assertEqual(new_selection["pairs"][0]["id"], f"chat:{good}")
        self.assertNotEqual(initial["digest"], new_selection["digest"])
        self.db.rate_response(good, None)
        self.assertEqual(self.learner.preview()["count"], 0)

    def test_digest_is_bound_to_model_before_worker_starts(self):
        self.example("first")
        initial = self.learner.preview()
        with patch.object(self.learner, "_run") as worker:
            with self.assertRaisesRegex(ValueError, "fresh preview"):
                self.learner.train(initial["digest"], model="qwen3.5-0.8b")
            with self.assertRaisesRegex(ValueError, "supported training model"):
                self.learner.train(initial["digest"], model="jarvis-qwen4:latest")
            worker.assert_not_called()

    def test_qwen4_export_contains_only_current_approved_examples_and_keeps_groups_apart(self):
        _, first = self.example("one")
        self.example("two")
        self.example("unrated", rating=None)
        before = qwen4_dataset.preview(self.learner)
        self.assertEqual((before["train_count"], before["evaluation_count"]), (1, 1))
        export = qwen4_dataset.export(self.learner, before["digest"])
        folder = Path(export["directory"])
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        for name in ("train.jsonl", "validation.jsonl", "manifest.json"):
            self.assertEqual((folder / name).stat().st_mode & 0o777, 0o600)
        train = json.loads((folder / "train.jsonl").read_text())
        test = json.loads((folder / "validation.jsonl").read_text())
        self.assertEqual(
            {train["messages"][0]["content"], test["messages"][0]["content"]},
            {"Question one", "Question two"},
        )
        manifest = json.loads((folder / "manifest.json").read_text())
        self.assertNotEqual(
            manifest["examples"]["train.jsonl"][0]["group"],
            manifest["examples"]["validation.jsonl"][0]["group"],
        )
        self.db.rate_response(first, None)
        with self.assertRaisesRegex(ValueError, "changed"):
            qwen4_dataset.export(self.learner, before["digest"])

    def test_train_requires_current_digest_and_idle_inference(self):
        _, message = self.example("first")
        preview = self.learner.preview()
        with open(str(self.db.path) + ".agent.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, "model is busy"):
                self.learner.train(preview["digest"])
        self.db.rate_response(message, "bad")
        with self.assertRaisesRegex(ValueError, "Review a fresh preview"):
            self.learner.train(preview["digest"])

    def test_atomic_candidate_selection_rollback_and_withdrawal(self):
        _, message = self.example("first")
        self.assertIsNone(self.learner.status()["active"])

        def worker(action, request, directory, _fd, **_options):
            assert action == "train"
            checksums = {}
            for name in ADAPTER_FILES:
                content = name.encode()
                (directory / name).write_bytes(content)
                checksums[name] = hashlib.sha256(content).hexdigest()
            profile = TRAINING_MODELS[request["model"]]
            return {
                "format": 1,
                "base": profile.base,
                "revision": profile.revision,
                "files": checksums,
                "training_message_ids": [row["id"] for row in request["pairs"]],
                "heldout_message_ids": [],
            }

        with patch.object(self.learner, "_run", side_effect=worker):
            initial = self.learner.train(self.learner.preview()["digest"])
            self.assertEqual(initial["state"], "candidate")
            self.assertEqual(self.learner.activate(initial["id"])["active"], initial["id"])
            self.example("second")
            next_run = self.learner.train(
                self.learner.preview("qwen3.5-0.8b")["digest"], model="qwen3.5-0.8b"
            )
            self.assertEqual(next_run["model"], "qwen3.5-0.8b")
            self.assertEqual(self.learner.activate(next_run["id"])["previous"], initial["id"])
        legacy_manifest = self.learner.root / initial["id"] / "manifest.json"
        old_run = json.loads(legacy_manifest.read_text())
        del old_run["model"]
        legacy_manifest.write_text(json.dumps(old_run))
        self.assertEqual(self.learner.adapter_model(initial["id"]), DEFAULT_TRAINING_MODEL)
        with patch.object(self.learner, "_run", return_value={"answer": "fixture"}) as worker:
            self.learner.ask("Test checkpoint selection")
            self.assertEqual(worker.call_args.args[1]["model"], "qwen3.5-0.8b")
        self.assertEqual(self.learner.rollback()["active"], initial["id"])
        self.db.rate_response(message, "bad")
        with self.assertRaisesRegex(ValueError, "withdrawn"):
            self.learner.ask("A synthetic question")
        args = build_parser().parse_args(["learn", "ask", "A synthetic question"])
        with self.assertRaisesRegex(ValueError, "withdrawn"):
            args.handler(self.settings, args)
        with self.assertRaisesRegex(ValueError, "withdrawn"):
            self.learner.activate(next_run["id"])
        with open(self.learner.root / next_run["id"] / ADAPTER_FILES[0], "ab") as file:
            file.write(b"wrong")
        with self.assertRaisesRegex(ValueError, "integrity"):
            self.learner.activate(next_run["id"])

    def test_worsened_loss_blocks_activation_rollback_and_active_inference(self):
        self.example("first")
        self.example("second")

        def train(action, request, directory, _fd, **_options):
            sums = {}
            for name in ADAPTER_FILES:
                (directory / name).write_bytes(name.encode())
                sums[name] = hashlib.sha256(name.encode()).hexdigest()
            profile = TRAINING_MODELS[request["model"]]
            return dict(
                format=1,
                base=profile.base,
                revision=profile.revision,
                files=sums,
                training_message_ids=[request["pairs"][0]["id"]],
                heldout_message_ids=[request["pairs"][1]["id"]],
                heldout_loss_before=2.1,
                heldout_loss_after=2.4,
            )

        with patch.object(self.learner, "_run", side_effect=train):
            result = self.learner.train(self.learner.preview()["digest"])
        ident = result["id"]
        self.assertIn("loss increased", result["activation_block"])
        path = self.learner.root / ident / "manifest.json"
        path.write_text(json.dumps({**result, "activation_block": None}))
        with self.assertRaisesRegex(ValueError, "Activation blocked"):
            self.learner.activate(ident)
        with self.db.connect() as c:
            self.learner._save_selection(c, ident, None)
        self.assertTrue(self.learner.status()["blocked"])
        self.assertIsNone(self.learner.status()["active"])
        with patch.object(self.learner, "_run", return_value={"answer": "test"}) as ask:
            with self.assertRaisesRegex(ValueError, "Activation blocked"):
                self.learner.ask("Synthetic")
            ask.assert_not_called()
            self.assertEqual(self.learner.ask("Synthetic", id=ident)["answer"], "test")
        with self.db.connect() as c:
            self.learner._save_selection(c, None, ident)
        self.assertIsNone(self.learner.rollback()["active"])

    def test_cancel_never_publishes_partial_artifact(self):
        self.example("first")
        cancel = threading.Event()

        def stopped(*_args, **_kwargs):
            cancel.set()
            raise Cancelled("Test stopped")

        with patch.object(self.learner, "_run", side_effect=stopped):
            with self.assertRaises(Cancelled):
                self.learner.train(self.learner.preview()["digest"], cancel=cancel)
        self.assertEqual(list(self.learner.root.iterdir()), [])
        self.assertEqual(self.learner.status()["runs"], [])

    def test_cancel_terminates_and_reaps_worker(self):
        self.example("first")
        cancel = threading.Event()
        pids = []
        self.learner.lab = self.root
        self.learner.python = Path(sys.executable)
        self.learner.worker = self.root / "fake_worker.py"
        self.learner.worker.write_text(
            "import json, os, time\n"
            "print(json.dumps({'stage':'training','pid':os.getpid()}),flush=True)\n"
            "time.sleep(30)\n"
        )

        def progress(event):
            if event["stage"] == "training":
                pids.append(event["pid"])
                cancel.set()

        with patch.object(PersonalLearning, "available", True):
            with self.assertRaises(Cancelled):
                self.learner.train(
                    self.learner.preview()["digest"], cancel=cancel, progress=progress
                )
        (pid,) = pids
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertEqual(self.learner.status()["runs"], [])

    def test_cli_entrypoints_are_routable(self):
        parser = build_parser()
        for args, action in [
            (["learn", "preview"], "preview"),
            (["learn", "train", "--digest", "test"], "train"),
            (["learn", "ask", "--base", "test"], "ask"),
            (["learn", "activate", "test"], "activate"),
            (["learn", "rollback"], "rollback"),
        ]:
            with self.subTest(args=args):
                self.assertEqual(parser.parse_args(args).learn_action, action)
