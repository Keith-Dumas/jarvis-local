"""Qwen 4 checkpoints use separate, reviewed export digests."""

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_release

from jarvis import learning_web, qwen4, qwen4_dataset
from jarvis.cli import build_parser
from jarvis.model_controls import save_policy
from jarvis.personal_learning import fingerprint
from jarvis.web import Handler


class QwenDatasetTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.jobs = learning_web.LearningJobs(SimpleNamespace(agent=self.agent))
        self.learner = self.jobs.backend
        for label in ("one", "two"):
            chat = self.db.create_conversation(label)
            turn = self.db.start_turn(chat, {}, [])
            self.db.add_message(chat, "user", f"Question {label}", turn_id=turn)
            self.db.add_message(
                chat, "assistant", f"Answer {label}", {"rating": "good"}, turn_id=turn
            )
            self.db.finish_turn(turn, "complete")
            self.message = self.db.transcript(chat)["messages"][-1]["id"]

    def route(self, action, body=None):
        handler = Mock(path="/api/learning/" + action)
        handler._keys = Handler._keys
        handler.server.app.learning = self.jobs
        handler._body.return_value = body
        method = "GET" if body is None else "POST"
        self.assertTrue(learning_web.route(handler, method, handler.path.partition("?")[0]))
        response, status = handler._json.call_args.args
        self.assertEqual(status, 200)
        return response

    def test_checkpoint_specific_digest_and_legacy_stock_compatibility(self):
        stock = qwen4_dataset.preview(self.learner)
        variant = qwen4_dataset.preview(self.learner, qwen4.ABLITERATED_MODEL)
        self.assertEqual(stock["model"], qwen4.MODEL)
        self.assertEqual(
            stock["digest"],
            fingerprint(
                {
                    "format": 1,
                    "base": qwen4_dataset.BASE,
                    "revision": qwen4.REVISION,
                    "pairs": stock["pairs"],
                }
            ),
        )
        self.assertNotEqual(stock["digest"], variant["digest"])
        self.assertEqual(stock["holdout_groups"], variant["holdout_groups"])
        with self.assertRaisesRegex(ValueError, "changed"):
            qwen4_dataset.export(self.learner, variant["digest"])
        with self.assertRaisesRegex(ValueError, "changed"):
            qwen4_dataset.export(self.learner, stock["digest"], qwen4.ABLITERATED_MODEL)
        for model in (None, [], "untrusted"):
            with self.assertRaisesRegex(ValueError, "checkpoint"):
                qwen4_dataset.export(self.learner, stock["digest"], model)
        self.assertFalse((self.root / "learning-datasets").exists())

    def test_dashboard_tracks_policy_and_exports_only_the_previewed_checkpoint(self):
        for policy, model in (
            ("qwen4", qwen4.MODEL),
            ("qwen4_abliterated", qwen4.ABLITERATED_MODEL),
        ):
            save_policy(self.db, policy)
            state = self.route("state")
            self.assertEqual(state["preferred_model"], model)
            options = {item["id"]: item for item in state["models"] if item.get("dataset_export")}
            self.assertEqual(set(options), set(qwen4.CHECKPOINTS))
            self.assertFalse(options[model]["available"])
            self.assertFalse(options[model]["trainable"])
            preview = self.route("preview?model=" + model)
            self.assertEqual(preview["model"], model)
            self.assertEqual((preview["train_count"], preview["evaluation_count"]), (1, 1))
            for extra in ({}, {"model": model}):
                result = self.route("export-qwen4", {"digest": preview["digest"], **extra})
                manifest = json.loads((Path(result["directory"]) / "manifest.json").read_text())
                self.assertEqual(result["model"], model)
                self.assertEqual(manifest["model"], model)
                self.assertEqual(manifest["digest"], preview["digest"])
                self.assertEqual(manifest["quant_source"], qwen4.CHECKPOINTS[model].source)
                self.assertEqual(manifest["quant_revision"], qwen4.CHECKPOINTS[model].revision)
            with self.assertRaisesRegex(ValueError, "checkpoint"):
                self.route("export-qwen4", {"digest": preview["digest"], "model": None})
            with self.assertRaisesRegex(ValueError, "supported training model"):
                self.route("train", {"digest": preview["digest"], "model": model})

    def test_review_withdrawn_during_sc117_export_discards_partial_dataset(self):
        model = qwen4.ABLITERATED_MODEL
        digest = qwen4_dataset.preview(self.learner, model)["digest"]
        write = qwen4_dataset._write

        def withdraw(path, contents):
            write(path, contents)
            if path.name == "manifest.json":
                self.db.rate_response(self.message, None)

        with patch.object(qwen4_dataset, "_write", side_effect=withdraw):
            with self.assertRaisesRegex(ValueError, "during export"):
                qwen4_dataset.export(self.learner, digest, model)
        self.assertEqual(list((self.root / "learning-datasets").iterdir()), [])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.route("export-qwen4", {"digest": digest})

    def test_cli_selects_sc117_and_defaults_to_stock_for_export(self):
        def run(*args):
            command = build_parser().parse_args(["learn", *args])
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(command.handler(self.settings, command), 0)
            return json.loads(output.getvalue())

        variant = run("preview", "--model", qwen4.ABLITERATED_MODEL)
        self.assertEqual(variant["model"], qwen4.ABLITERATED_MODEL)
        with self.assertRaisesRegex(ValueError, "changed"):
            run("export-qwen4", "--digest", variant["digest"])
        result = run(
            "export-qwen4", "--model", qwen4.ABLITERATED_MODEL, "--digest", variant["digest"]
        )
        self.assertEqual(result["model"], qwen4.ABLITERATED_MODEL)
        stock = run("preview", "--model", qwen4.MODEL)
        self.assertEqual(run("export-qwen4", "--digest", stock["digest"])["model"], qwen4.MODEL)

    def test_only_candidate_requests_pass_one_exact_thread_filter(self):
        with patch.object(self.jobs.dataset, "candidates", return_value={}) as candidates:
            self.route("candidates?platform=instagram&thread_id=chat%2Fone")
            candidates.assert_called_once_with(
                {"platform": "instagram", "thread_id": "chat/one"}, limit=12, cursor=None
            )
            with self.assertRaisesRegex(ValueError, "once"):
                self.route("candidates?platform=instagram&thread_id=one&thread_id=two")
            with self.assertRaisesRegex(ValueError, "fields"):
                self.route("reviewed?thread_id=one")
