"""Synthetic Qwen plans, uploads and authenticated Learning control paths."""

import hashlib
import json
import os
import struct
import tempfile
import threading
import time
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import test_release
import test_verify_qwen4_trial

from jarvis import (
    auto_learning,
    model_drop,
    qwen4,
    qwen4_adapters,
    qwen4_compare,
    qwen4_dataset,
    qwen4_lengths,
    qwen4_trial,
)
from jarvis.learning_web import IDLE_DELAY
from jarvis.qwen4_trial import latest as local_latest
from jarvis.qwen4_trial import run as local_trial
from jarvis.streaming import Cancelled
from jarvis.web import LocalServer, WebApp

MODEL = qwen4.ABLITERATED_MODEL
PARTS = (b"synthetic model", b"synthetic model second part")


class AutomaticLearningTests(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        super().setUp()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runtime = root / "qwen"
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "JARVIS_QWEN4_HOME": str(self.runtime),
                    "JARVIS_MODEL_LAB_HOME": str(root / "lab"),
                },
            )
        )
        self.enterContext(patch.object(model_drop, "DROP", root / "drop"))
        self.enterContext(patch.object(qwen4_trial, "LAB", root / "lab"))
        (self.runtime / "runtime").mkdir(parents=True)
        runner = self.runtime / "runtime/llama-server"
        runner.write_bytes(b"fixture")
        runner.chmod(0o700)
        profile = replace(
            qwen4.CHECKPOINTS[MODEL],
            shards=tuple((len(p), hashlib.sha256(p).hexdigest()) for p in PARTS),
        )
        self.enterContext(patch.dict(qwen4.CHECKPOINTS, {MODEL: profile}))
        self.fit = self.enterContext(
            patch.object(qwen4_lengths, "preflight", side_effect=lambda m, p: [42] * len(p))
        )
        self.resources = self.enterContext(patch.object(qwen4_trial, "check_resources"))
        self.enterContext(
            patch.object(qwen4_trial, "installed", side_effect=lambda m: bool(qwen4.assets(m)))
        )
        self.train = self.enterContext(patch.object(qwen4_trial, "run", return_value={"steps": 1}))
        self.latest = self.enterContext(patch.object(qwen4_trial, "latest", return_value=None))
        self.agent.settings = replace(self.settings, import_watch=False)
        self.app = WebApp(self.agent, "synthetic-web-token" * 3)
        self.jobs = self.app.learning
        self.addCleanup(self.app.executor.shutdown)
        self.addCleanup(self.jobs.close)
        for topic in ("red", "green", "blue"):
            self.add_pair(topic)
        self.preview = qwen4_dataset.preview(self.jobs.backend, MODEL)
        self.ids = [p["id"] for p in self.preview["pairs"]][:2]
        self.assertEqual(len(self.ids), 2)
        self.digest = self.preview["digest"]
        self.paths = [model_drop.DROP / n for n in model_drop.names(MODEL)]

    def add_pair(self, topic):
        conv = self.db.create_conversation("Test")
        turn = self.db.start_turn(conv, {}, [])
        self.db.add_message(conv, "user", "Question about " + topic, turn_id=turn)
        self.db.add_message(
            conv, "assistant", "The answer is " + topic, {"rating": "good"}, turn_id=turn
        )
        self.db.finish_turn(turn, "complete")

    def plan(self, trigger="drop"):
        return self.jobs.plans.configure(MODEL, trigger, self.digest, self.ids)["plan"]

    def drop(self):
        model_drop.ensure_folder(self.settings)
        for path, data in zip(self.paths, PARTS, strict=True):
            path.write_bytes(data)
        return model_drop.inspect(MODEL)["stamps"]

    def install(self):
        return model_drop.prepare(MODEL, "drop", self.drop(), threading.Event(), lambda _: None)

    def tick(self):
        self.jobs.last_active = time.monotonic() - IDLE_DELAY - 1
        self.jobs.maybe_train()
        if self.jobs.worker:
            self.jobs.worker.join(3)
            self.assertFalse(self.jobs.worker.is_alive())

    def reviewed_replies(self):
        self.install()
        qwen4_trial.LAB.mkdir(mode=0o700)
        self.train.side_effect = local_trial
        self.latest.side_effect = local_latest
        self.enterContext(patch.object(qwen4_trial, "_step", side_effect=self.fake_worker))
        self.runner = self.enterContext(
            patch.object(qwen4_compare, "runner", return_value=nullcontext("fixture.sock"))
        )
        self.answer = test_verify_qwen4_trial.VerifyTrialTests.synthetic_answers
        self.probes = self.enterContext(
            patch.object(qwen4_compare, "chat", side_effect=self.answer)
        )
        source = self.root / "instagram-sample.json"
        source.write_text(
            json.dumps(
                {
                    "thread_path": "inbox/test",
                    "messages": [
                        {
                            "sender_name": sender,
                            "timestamp_ms": 1700000000000 + i * 1000,
                            "content": text,
                        }
                        for i, (sender, text) in enumerate(
                            [("Peer", "Fixture greeting?"), ("Writer", "Fixture welcome.")]
                        )
                    ],
                }
            )
        )
        self.app.imports.import_path(source)
        with self.db.connect() as db:
            db.execute("INSERT INTO import_identities VALUES ('instagram','Writer','now')")
            db.execute("INSERT INTO import_identities VALUES ('chatgpt','user','now')")
            for i, role in enumerate(("assistant", "user")):
                db.execute(
                    "INSERT INTO import_records(id,platform,kind,native_id,thread_id,title,author,"
                    "role,occurred_at,content,created_at,metadata)"
                    " VALUES (?,'chatgpt','message','','plans','Plans',?,?,?,?,?,'{}')",
                    (f"{i:064x}", role, role, f"2026-01-02T09:00:0{i}Z", "Fixture " + role, "now"),
                )
        for platform in ("chatgpt", "instagram"):
            scope = {"platform": platform}
            [pair] = self.jobs.dataset.candidates(scope)["candidates"]
            self.jobs.dataset.review_style(
                pair["records"][-1]["id"], pair["revision"], "approve", scope
            )
        preview = qwen4_dataset.preview(self.jobs.backend, MODEL)
        self.ids = [p["id"] for p in preview["pairs"] if p["id"].startswith("style:")]
        self.digest = preview["digest"]
        self.assertEqual(len(self.ids), 2)

    def fake_worker(self, args, work, name, env, cancel, progress, *, lock_fd, data=None):
        if data is None:
            adapter = args[-1] / "adapter-f16.gguf"
            adapter.write_bytes(struct.pack("<4sIQQ", b"GGUF", 3, 12, 10) + b"Fixture")
            adapter.chmod(0o600)
            return
        self.assertEqual({p["answer"] for p in data}, {"Fixture user", "Fixture welcome."})
        [held] = [str(i) for i, row in enumerate(data) if row["holdout"]]
        args[-2].mkdir(mode=0o700)
        report = args[-2] / "trial.json"
        report.write_text(
            json.dumps(
                {
                    "steps": 1,
                    "used_indices": [0, 1],
                    "skipped_indices": [],
                    "duration_s": 0.5,
                    "checkpoint": args[2].name,
                    "holdout_loss_before": {held: 2.0},
                    "holdout_loss_after": {held: 1.5},
                }
            )
        )
        report.chmod(0o600)

    def enable_checks(self):
        return self.jobs.plans.configure(
            MODEL, "installed", self.digest, self.ids, owner_checks=True
        )["plan"]

    def test_checked_plan_excludes_ratings_and_revalidates_owner_before_training(self):
        with self.assertRaisesRegex(ValueError, "writing replies"):
            self.jobs.plans.configure(MODEL, "drop", self.digest, self.ids, owner_checks=True)
        with self.assertRaisesRegex(ValueError, "whether"):
            self.jobs.plans.configure(MODEL, "drop", self.digest, self.ids, owner_checks="no")
        self.reviewed_replies()
        plan = self.enable_checks()
        self.assertEqual((plan["training"], plan["held_out"]), (1, 1))
        with self.db.connect() as db:
            db.execute("DELETE FROM import_identities WHERE platform='instagram'")
        self.tick()
        self.assertEqual(self.jobs.plans.status(MODEL)["plan"]["state"], "error")
        self.train.assert_not_called()
        self.runner.assert_not_called()

    def test_checked_plan_saves_regressions_and_does_not_retrain_or_overwrite(self):
        self.reviewed_replies()
        self.enable_checks()
        self.tick()
        plan = self.jobs.plans.status(MODEL)["plan"]
        self.assertEqual(plan["state"], "blocked", self.jobs.job)
        result = self.jobs.job["result"]
        self.assertEqual(result["id"], result["adapter_id"])
        self.assertEqual(result["evaluation"]["regressions"], ["selects_search"])
        self.assertNotIn("Fixture", str(self.probes.call_args_list))
        self.assertNotIn("Fixture", json.dumps([plan, result]))
        self.assertIsNone(qwen4_adapters.status(self.jobs.backend, MODEL)["active"])
        with self.assertRaisesRegex(ValueError, "failed checks"):
            qwen4_adapters.activate(self.jobs.backend, MODEL, result["id"])
        self.enable_checks()
        self.tick()
        self.train.assert_called_once()
        self.runner.assert_called_once()
        self.assertEqual(self.jobs.plans.status(MODEL)["plan"]["state"], "blocked")

    def test_checked_plan_rejects_media_added_to_context_before_work(self):
        self.reviewed_replies()
        self.enable_checks()
        with self.db.connect() as db:
            db.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.non_text_parts',1) "
                "WHERE platform='chatgpt' AND role='assistant'"
            )
        self.tick()
        self.assertEqual(self.jobs.plans.status(MODEL)["plan"]["state"], "error")
        self.train.assert_not_called()
        self.runner.assert_not_called()

    def test_interrupted_evaluator_transport_preserves_stop_and_corrupt_reports(self):
        self.reviewed_replies()
        self.enable_checks()

        def disconnected(*args, **kwargs):
            self.jobs.cancel_current()
            raise ConnectionResetError("Test runner stopped")

        self.probes.side_effect = disconnected
        self.tick()
        self.assertEqual(self.jobs.plans.status(MODEL)["plan"]["state"], "stopped")
        [folder] = qwen4_trial.LAB.glob("jarvis-reviewed.*/candidate")
        report = folder / "evaluation.json"
        self.assertFalse(report.exists())
        report.write_text("invalid")
        report.chmod(0o600)
        self.enable_checks()
        self.tick()
        self.assertEqual(self.jobs.plans.status(MODEL)["plan"]["state"], "error")
        self.train.assert_called_once()
        self.runner.assert_called_once()
        self.assertEqual(report.read_text(), "invalid")

    def test_interrupted_checks_block_activation_until_reenabled_and_rollback_is_manual(self):
        self.reviewed_replies()
        self.enable_checks()
        self.probes.side_effect = Cancelled("Stopped")
        self.tick()
        self.assertEqual(self.jobs.plans.status(MODEL)["plan"]["state"], "stopped")
        backend = self.jobs.backend
        [candidate] = qwen4_adapters.status(backend, MODEL)["candidates"]
        with self.assertRaisesRegex(ValueError, "Test writing and tools"):
            qwen4_adapters.activate(backend, MODEL, candidate["id"])
        self.tick()
        self.runner.assert_called_once()
        self.probes.side_effect = lambda a, m, q, scale, **kw: self.answer(a, m, q, 0, **kw)
        self.enable_checks()
        self.tick()
        self.assertEqual(self.jobs.plans.status(MODEL)["plan"]["state"], "complete", self.jobs.job)
        self.train.assert_called_once()
        self.assertIsNone(qwen4_adapters.status(backend, MODEL)["active"])
        ident = candidate["id"]
        self.assertEqual(qwen4_adapters.activate(backend, MODEL, ident)["active"], ident)
        self.assertIsNone(qwen4_adapters.rollback(backend, MODEL)["active"])
        report = Path(self.jobs.job["result"]["directory"]) / "candidate/evaluation.json"
        report.unlink()
        self.assertIsNone(qwen4_adapters.rollback(backend, MODEL)["active"])
        self.assertIsNone(qwen4_adapters.status(backend, MODEL)["previous"])

    def test_plan_rejects_swapped_adapter_before_evaluation(self):
        self.reviewed_replies()
        self.enable_checks()
        self.train.side_effect = lambda *a, **kw: {**local_trial(*a, **kw), "adapter_id": "b" * 64}
        self.tick()
        self.assertEqual(self.jobs.plans.status(MODEL)["plan"]["state"], "error")
        self.runner.assert_not_called()

    def test_stable_files_once_pinned_subset_and_whole_group_holdout(self):
        plan = self.plan()
        self.assertEqual((plan["state"], plan["training"], plan["held_out"]), ("waiting", 1, 1))
        self.assertNotIn("ids", plan)
        self.drop()
        self.add_pair("unrelated newer approval")
        self.tick()
        self.assertIsNone(self.jobs.worker)
        self.tick()
        self.assertEqual(self.jobs.job["state"], "complete", self.jobs.job)
        self.assertEqual(self.train.call_args.kwargs["original_ids"], self.ids)
        self.assertEqual(self.train.call_args.args[3], plan["digest"])
        self.assertNotEqual(plan["digest"], self.digest)
        self.assertTrue(qwen4.assets(MODEL))
        self.assertEqual([p.read_bytes() for p in self.paths], list(PARTS))
        self.assertEqual(self.jobs.plans.status(MODEL)["plan"]["state"], "complete")
        self.tick()
        self.train.assert_called_once()

    def test_idle_gate_preload_warm_model_and_low_memory(self):
        self.install()
        self.plan("installed")
        self.jobs.maybe_train()
        self.assertIsNone(self.jobs.worker)
        with patch.object(self.app, "loading", object()):
            self.tick()
            with self.assertRaises(ValueError):
                self.jobs._run("qwen-trial", self.train)
        with patch.object(self.app.warm, "snapshot", return_value={"model": MODEL}):
            self.tick()
        self.resources.assert_not_called()
        self.resources.side_effect = ValueError("Insufficient memory")
        self.tick()
        self.assertIn("Insufficient memory", self.jobs.plans.status(MODEL)["plan"]["reason"])
        self.assertIsNone(self.jobs.worker)
        self.resources.side_effect = None
        self.tick()
        self.train.assert_called_once()

    def test_revoke_before_training_does_not_install_or_retry(self):
        self.plan()
        self.drop()
        self.tick()
        with self.db.connect() as c:
            c.execute("UPDATE messages SET metadata='{}' WHERE id=?", (int(self.ids[0][5:]),))
        self.tick()
        self.assertEqual(self.jobs.job["state"], "error")
        self.assertEqual(self.jobs.plans.status(MODEL)["plan"]["state"], "error")
        self.assertFalse(qwen4.assets(MODEL))
        self.tick()
        self.train.assert_not_called()

    def test_saved_plan_rechecks_rated_text_before_processing_model(self):
        self.install()
        self.add_pair("my password is example")
        # Emulate a saved plan from a version with a less strict filter.
        with patch("jarvis.personal_learning.SENSITIVE") as previous:
            previous.search.return_value = None
            preview = qwen4_dataset.preview(self.jobs.backend, MODEL)
            ids = [p["id"] for p in preview["pairs"]]
            self.assertEqual(len(ids), 4)
            self.jobs.plans.configure(MODEL, "installed", preview["digest"], ids)
        with patch.object(model_drop, "prepare") as prepare:
            self.tick()
            prepare.assert_not_called()
        self.assertEqual(self.jobs.plans.status(MODEL)["plan"]["state"], "error")
        self.train.assert_not_called()

    def test_invalid_selection_and_unfit_examples_fail_closed(self):
        with self.assertRaises(ValueError):
            self.plan("installed")
        for ids in ([], self.ids[:1], self.ids[::-1], self.ids * 2, ["chat:42", "../../file"]):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                self.jobs.plans.configure(MODEL, "drop", self.digest, ids)
        self.install()
        self.fit.side_effect = lambda m, p: [1, 1_000_000]
        with self.assertRaisesRegex(ValueError, "fits"):
            self.plan("installed")
        self.add_pair("different")
        with self.assertRaisesRegex(ValueError, "dataset changed"):
            self.plan()
        self.assertEqual(self.jobs.plans.status(MODEL)["plan"]["state"], "off")

    def test_file_shape_hash_links_and_existing_installation(self):
        stamps = self.drop()
        first = self.paths[0]
        first.write_bytes(PARTS[0][:-1])
        self.assertFalse(model_drop.inspect(MODEL)["ready"])
        with self.assertRaisesRegex(ValueError, "changed"):
            model_drop.prepare(MODEL, "drop", stamps, threading.Event(), lambda _: None)
        first.write_bytes(b"X" * len(PARTS[0]))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            model_drop.prepare(
                MODEL,
                "drop",
                model_drop.inspect(MODEL)["stamps"],
                threading.Event(),
                lambda _: None,
            )
        self.assertFalse(qwen4.assets(MODEL))
        first.unlink()
        first.symlink_to(self.paths[1])
        with self.assertRaisesRegex(ValueError, "Links"):
            model_drop.inspect(MODEL)
        first.unlink()
        target = self.runtime / "models" / qwen4.CHECKPOINTS[MODEL].folder
        target.mkdir()
        (target / "existing").write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "No files were replaced"):
            self.install()
        self.assertEqual((target / "existing").read_bytes(), b"keep")

    def test_installation_recheck_detects_replacement(self):
        verified = self.install()
        first = qwen4.assets(MODEL)[1]
        first.write_bytes(b"z" * len(PARTS[0]))
        with self.assertRaisesRegex(ValueError, "changed"):
            model_drop.check_installed(MODEL, verified)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            model_drop.prepare(MODEL, "installed", None, threading.Event(), lambda _: None)

    def test_disable_during_training_wins(self):
        self.install()
        self.plan("installed")
        started = threading.Event()

        def train(*args, cancel, **kwargs):
            started.set()
            if cancel.wait(3):
                raise Cancelled("Cancelled")

        self.train.side_effect = train
        self.jobs.last_active = time.monotonic() - IDLE_DELAY - 1
        self.jobs.maybe_train()
        self.assertTrue(started.wait(2))
        self.jobs.plans.disable(MODEL)
        self.tick()
        self.assertEqual(self.jobs.job["state"], "cancelled")
        self.assertEqual(self.jobs.plans.status(MODEL)["plan"]["state"], "off")
        self.train.assert_called_once()

    def test_claim_once_and_recover_after_interruption(self):
        self.plan()
        plans = self.jobs.plans
        saved = plans._load(MODEL)
        plans._update(MODEL, saved, state="running")
        with self.assertRaises(Cancelled):
            auto_learning.Plans(self.jobs)._update(MODEL, saved, state="running")
        self.assertEqual(plans.status(MODEL)["plan"]["state"], "interrupted")
        self.tick()
        self.train.assert_not_called()
        plans.disable(MODEL)
        with self.assertRaises(Cancelled):
            plans._update(MODEL, saved, state="complete")
        with self.db.connect() as c:
            c.execute(
                "UPDATE app_settings SET value=? WHERE name=?",
                ("bad json", auto_learning.PREFIX + MODEL),
            )
        self.assertEqual(plans.status(MODEL)["plan"]["state"], "off")

    def test_existing_trial_is_not_retrained(self):
        self.install()
        self.plan("installed")
        self.latest.return_value = {"steps": 1}
        self.tick()
        self.train.assert_not_called()
        self.assertEqual(self.jobs.plans.status(MODEL)["plan"]["state"], "complete")

    def test_reopening_a_plan_does_not_select_new_approvals(self):
        self.plan()
        self.add_pair("more replies")
        pairs = self.jobs.backend.preview()["pairs"]
        saved = self.jobs.plans.selection(MODEL, pairs)
        self.assertEqual([pairs[i]["id"] for i in saved["indices"]], self.ids)
        self.assertIsNone(self.jobs.plans.selection(qwen4.MODEL, pairs))
        with self.db.connect() as c:
            c.execute("UPDATE messages SET metadata='{}' WHERE id=?", (int(self.ids[0][5:]),))
        saved = self.jobs.plans.selection(MODEL, self.jobs.backend.preview()["pairs"])
        self.assertEqual(saved["total"], 2)
        self.assertEqual(len(saved["indices"]), 1)

    def test_authenticated_learning_routes(self):
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        path = "/api/learning/qwen-"
        body = {"model": MODEL, "digest": self.digest, "trigger": "drop", "ids": self.ids}
        self.assertIn(self.request(path + "plan", body, {"Authorization": ""})[0], (401, 403))
        for checks in (True, "true", 0):
            self.assertEqual(self.request(path + "plan", {**body, "owner_checks": checks})[0], 400)
        status, response, _ = self.request(path + "plan", body)
        self.assertEqual(status, 200, response)
        self.assertEqual(json.loads(response)["plan"]["training"], 1)
        self.assertEqual(self.request(path + "disable", {"model": MODEL})[0], 200)
        for action in ("activate", "evaluate"):
            self.assertEqual(
                self.request(path + action, {"model": MODEL, "adapter_id": "../../bad"})[0], 400
            )
        with patch.object(qwen4_adapters, "evaluate", return_value={"total": 2}) as evaluate:
            self.assertEqual(
                self.request(path + "evaluate", {"model": MODEL, "adapter_id": "a" * 64})[0], 202
            )
            self.jobs.worker.join(2)
            evaluate.assert_called_once()
        with patch.object(qwen4_adapters, "activate", return_value={}) as activate:
            self.assertEqual(
                self.request(path + "activate", {"model": MODEL, "adapter_id": None})[0], 200
            )
            activate.assert_called_once_with(self.jobs.backend, MODEL, None)
