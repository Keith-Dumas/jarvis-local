"""Qwen trials reject duplicate pairs across the split without invalidating history."""

import threading
from types import SimpleNamespace
from unittest.mock import patch

import test_release

from jarvis import learning_web, model_drop, qwen4, qwen4_compare, qwen4_dataset, qwen4_trial

MODEL = qwen4.ABLITERATED_MODEL


class SplitTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.jobs = learning_web.LearningJobs(SimpleNamespace(agent=self.agent))
        self.addCleanup(self.jobs.close)
        self.learner = self.jobs.backend
        for prompt, reply in (("Straße?", "x  y"), ("STRASSE?", "Ｘ y")):
            chat = self.db.create_conversation("Synthetic")
            turn = self.db.start_turn(chat, {}, [])
            self.db.add_message(chat, "user", prompt, turn_id=turn)
            self.db.add_message(chat, "assistant", reply, {"rating": "good"}, turn_id=turn)
            self.db.finish_turn(turn, "complete")
        self.selection = qwen4_dataset.preview(self.learner, MODEL)
        self.digest = self.selection["digest"]
        self.ids = [p["id"] for p in self.selection["pairs"]]
        self.enterContext(patch.object(qwen4_trial, "installed", return_value=True))
        self.enterContext(
            patch.object(qwen4, "assets", return_value=("unused", self.root / "fake"))
        )
        self.enterContext(patch.object(qwen4_dataset, "trial_fit", return_value=None))

    def test_only_complete_pairs_across_splits_are_blocked(self):
        selection = self.selection
        self.assertTrue(qwen4_dataset.has_split_overlap(selection))
        keys = qwen4_dataset.comparison_keys(selection["pairs"])
        self.assertEqual(keys[0], keys[1])
        self.assertFalse(
            qwen4_dataset.has_split_overlap(selection, {"limit": 64, "lengths": [64, 65]})
        )
        self.assertTrue(
            qwen4_dataset.has_split_overlap(selection, {"limit": 64, "lengths": [64, 64]})
        )
        self.assertFalse(qwen4_dataset.has_split_overlap({**selection, "holdout_groups": []}))
        first, second = selection["pairs"]
        for key in ("question", "answer"):
            partial = [{**first, key: first[key] + "!"}, second]
            self.assertFalse(qwen4_dataset.has_split_overlap({**selection, "pairs": partial}))

    def test_manual_and_pinned_trials_fail_before_model_eviction(self):
        with (
            patch.object(qwen4_trial, "release_idle") as evict,
            patch.object(qwen4_trial, "check_resources", side_effect=AssertionError),
        ):
            with self.assertRaisesRegex(ValueError, "same prompt and reply"):
                self.jobs.qwen_trial(self.digest, MODEL)
            self.assertIsNone(self.jobs.job)
            for ids in (None, self.ids):
                with self.assertRaisesRegex(ValueError, "same prompt and reply"):
                    qwen4_trial.run(self.learner, MODEL, "reviewed", self.digest, original_ids=ids)
            evict.assert_not_called()

    def test_new_and_pending_automatic_plans_fail_before_model_setup(self):
        plans = self.jobs.plans
        with self.assertRaisesRegex(ValueError, "same prompt and reply"):
            plans.configure(MODEL, "installed", self.digest, self.ids)
        self.assertEqual(plans._load(MODEL)["state"], "off")
        legacy = dict(
            key="a" * 32,
            state="idle",
            trigger="installed",
            ids=self.ids,
            digest=self.digest,
            training=1,
            held_out=1,
        )
        plans._save(MODEL, legacy)
        with (
            patch.object(qwen4_trial, "latest", return_value=None),
            patch.object(model_drop, "prepare", side_effect=AssertionError),
            self.assertRaisesRegex(ValueError, "same prompt and reply"),
        ):
            plans._work(MODEL, legacy, None, threading.Event(), lambda _: None)
        self.assertEqual(plans._load(MODEL)["state"], "error")

    def test_legacy_approval_and_manifest_reconstruction_keep_original_split(self):
        rows, manifest = qwen4_trial.prepare(
            self.learner, MODEL, "reviewed", self.digest, original_ids=self.ids
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(row["holdout"] for row in rows), 1)
        self.assertEqual(manifest["digest"], self.digest)
        self.assertEqual(manifest["example_ids"], self.ids)
        qwen4_compare.check_approvals(self.learner, manifest)
