import json
from unittest.mock import patch

from test_instagram_people import InstagramFixture

from jarvis import qwen4, qwen4_compare, qwen4_dataset, qwen4_trial
from jarvis.identity import OwnerIdentityService
from jarvis.learning_dataset import LearningDataset
from jarvis.learning_review import approve_batch, instagram_sample
from jarvis.personal_learning import PersonalLearning
from jarvis.read_snapshot import snapshot


class ReviewTest(InstagramFixture):
    def setUp(self):
        super().setUp()
        self.ds = LearningDataset(self.db)
        for i, word in enumerate(("blue", "red", "green", "orange", "steel", "amber", "gold")):
            sample = self.root / f"instagram-{i}.json"
            messages = [
                ("Taylor", "Where did it go?"),
                ("Robin", f"Found a {word} lamp"),
                ("Taylor", "What about tomorrow?"),
                ("Robin", f"Look for {word} paper"),
                ("Taylor", "Please send your address"),
                ("Robin", "My email is me@example.org"),
            ]
            sample.write_text(
                json.dumps(
                    {
                        "thread_path": word,
                        "messages": [
                            {
                                "sender_name": a,
                                "timestamp_ms": 1700000000000 + j * 1000,
                                "content": b,
                            }
                            for j, (a, b) in enumerate(messages)
                        ],
                    }
                )
            )
            self.imports.import_path(sample)
        self.batch = instagram_sample(self.ds)
        self.items = [
            {
                "record_id": p["records"][-1]["id"],
                "revision": p["revision"],
                "filters": {"platform": "instagram", "thread_id": p["records"][-1]["thread_id"]},
            }
            for p in self.batch["candidates"]
        ]

    def test_balanced_pending_set_and_selected_approval(self):
        self.assertEqual((len(self.items), self.batch["conversations"]), (12, 6))
        self.assertNotIn("@example.org", str(self.batch))
        self.assertEqual(self.ds.training_pairs(), [])
        self.assertEqual(approve_batch(self.ds, self.items[:3]), {"approved": 3})
        self.assertEqual(len(self.ds.training_pairs()), 3)
        self.assertTrue(
            all(x["state"] == "pending" for x in instagram_sample(self.ds)["candidates"])
        )

    def test_warm_review_reloads_only_current_text_and_never_caches_messages(self):
        with patch.object(self.ds, "candidates", side_effect=AssertionError("Unexpected scan")):
            repeat = instagram_sample(self.ds)
            self.assertEqual(repeat, self.batch)
            repeat["candidates"][0]["records"][0]["author"] = "tampered"
            repeat["candidates"][0]["answer"] = "tampered"
            self.assertEqual(instagram_sample(self.ds), self.batch)
        with snapshot(self.db) as (_, cache):
            for item in self.batch["candidates"]:
                self.assertNotIn(item["question"], repr(cache))
                self.assertNotIn(item["answer"], repr(cache))
        excluded, withdrawn = self.items[:2]
        self.ds.review_style(**excluded, decision="exclude")
        current = instagram_sample(self.ds)["candidates"]
        self.assertNotIn("style:" + excluded["record_id"], [item["id"] for item in current])
        with self.db.connect() as db:
            db.execute(
                "UPDATE import_records SET metadata=? WHERE id=?",
                (json.dumps({"withdrawn": True}), withdrawn["record_id"]),
            )
        current = instagram_sample(self.ds)["candidates"]
        self.assertNotIn("style:" + withdrawn["record_id"], [item["id"] for item in current])
        identities = OwnerIdentityService(self.db)
        identities.replace_aliases([], identities.snapshot()["review_token"])
        self.assertEqual(instagram_sample(self.ds), {"candidates": [], "conversations": 0})

    def test_one_snapshot_across_review_even_during_cross_connection_commit(self):
        original = self.ds.candidates
        with self.db.connect() as db:
            db.execute("INSERT INTO app_settings(name,value) VALUES('force_refresh','1')")

        def concurrent_withdrawal(*args, **kwargs):
            if calls.call_count == 2:
                with self.db.connect() as db:
                    db.execute("UPDATE import_records SET metadata='{\"withdrawn\":true}'")
            return original(*args, **kwargs)

        with patch.object(self.ds, "candidates", side_effect=concurrent_withdrawal) as calls:
            self.assertEqual(instagram_sample(self.ds), self.batch)
            self.assertGreater(calls.call_count, 1)
        self.assertEqual(instagram_sample(self.ds), {"candidates": [], "conversations": 0})
        self.assertEqual(self.people.coverage()["messages"], 0)
        with self.assertRaises(ValueError):
            approve_batch(self.ds, self.items)

    def test_reject_stale_duplicate_or_excluded_and_roll_back_entire_batch(self):
        first, second = self.items[:2]
        for items in (
            [],
            [first] * 13,
            [first, first],
            [first, {**second, "revision": "bad"}],
            [first, {"record_id": "wrong"}],
        ):
            with self.assertRaises(ValueError):
                approve_batch(self.ds, items)
        self.ds.review_style(**second, decision="exclude")
        with self.assertRaises(ValueError):
            approve_batch(self.ds, [first, second])
        self.assertEqual(self.ds.training_pairs(), [])
        self.assertEqual(len(self.ds.reviewed()["examples"]), 1)

    def test_saved_trial_accepts_more_reviews_but_rejects_changed_text(self):
        selected = self.items[:4]
        approve_batch(self.ds, selected)
        model = qwen4.ABLITERATED_MODEL
        learner = PersonalLearning(self.settings, self.db)
        digest = qwen4_dataset.preview(learner, model)["digest"]
        _, manifest = qwen4_trial.prepare(learner, model, "reviewed", digest)
        approve_batch(self.ds, self.items[4:6])
        self.assertNotEqual(qwen4_dataset.preview(learner, model)["digest"], digest)
        qwen4_compare.check_approvals(learner, manifest)
        with self.db.connect() as db:
            db.execute(
                "UPDATE import_records SET content=? WHERE id=?",
                ("A changed answer", selected[0]["record_id"]),
            )
        with self.assertRaisesRegex(ValueError, "changed"):
            qwen4_compare.check_approvals(learner, manifest)
        rows = self.ds.candidates(selected[0]["filters"])["candidates"]
        row = next(r for r in rows if r["records"][-1]["id"] == selected[0]["record_id"])
        self.assertEqual(row["state"], "stale")
        self.assertNotIn(row["id"], [r["id"] for r in instagram_sample(self.ds)["candidates"]])

    def test_malformed_saved_ids_are_never_accepted(self):
        for ids in (
            None,
            [],
            ["chat:1", "chat:1"],
            [None, "chat:2"],
            ["chat:1", "other:42"],
            ["chat:9223372036854775808", "chat:2"],
        ):
            with self.assertRaises(ValueError):
                qwen4_dataset.reviewed_snapshot(None, qwen4.MODEL, ids)
