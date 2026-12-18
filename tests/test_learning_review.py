import json
from unittest.mock import patch

from test_instagram_people import InstagramFixture

from jarvis import qwen4, qwen4_compare, qwen4_dataset, qwen4_trial
from jarvis.identity import OwnerIdentityService
from jarvis.learning_dataset import LearningDataset, _digest
from jarvis.learning_review import approve_batch, instagram_sample, new_conversations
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

    def test_discovery_prefers_fitting_alternatives_without_approving_anything(self):
        model = qwen4.ABLITERATED_MODEL
        unmeasured = new_conversations(self.ds, "instagram")
        primary = {e["id"] for e in unmeasured["candidates"]}
        self.assertEqual(len(primary), 7)

        def trial_fit(selected, rows, holdout):
            self.assertEqual(selected, model)
            self.assertLessEqual(len(rows), 48)
            self.assertNotIn("@example.org", str(rows))
            return {"limit": 64, "lengths": [65 if e["id"] in primary else 58 for e in rows]}

        with patch.object(qwen4_dataset, "trial_fit", side_effect=trial_fit) as fit:
            page = new_conversations(self.ds, "instagram", model)
            fit.assert_called_once()
            self.assertEqual(page, new_conversations(self.ds, "instagram", model))
        self.assertEqual(page["conversations"], 7)
        self.assertEqual(page["over_limit"], 0)
        for pair in page["candidates"]:
            self.assertNotIn(pair["id"], primary)
            self.assertEqual(pair["tokens"], 58)
            self.assertEqual(pair["state"], "pending")
        self.assertFalse(self.ds.training_pairs())

    def test_attachment_caption_invalidates_pair_even_at_approval_time(self):
        example = self.batch["candidates"][0]
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET metadata=? WHERE id=?",
                (json.dumps({"attachments": [{"kind": "photos"}]}), example["records"][0]["id"]),
            )
        with self.assertRaisesRegex(ValueError, "text-only"):
            approve_batch(self.ds, self.items[:1])
        self.assertFalse(self.ds.training_pairs())
        self.assertNotIn(
            example["id"], [row["id"] for row in instagram_sample(self.ds)["candidates"]]
        )

    def test_sparse_chatgpt_threads_find_short_exchanges_across_a_bounded_page(self):
        threads = sorted((str(n) for n in range(162)), key=lambda t: _digest(["chatgpt", t]))
        with self.db.connect() as c:
            for n, thread in enumerate(threads):
                prompt = "Which trail?" if n in (35, 64, 122, 128, 161) else "Long text " * 32
                for i, (role, text) in enumerate(
                    (("assistant", prompt), ("user", f"The {n:x} path."))
                ):
                    c.execute(
                        "INSERT INTO import_records(id,platform,kind,native_id,thread_id,title,author,"
                        "role,occurred_at,content,created_at,metadata)"
                        " VALUES (?,'chatgpt','message','',?,'Trails',?,?,?,?,?,'{}')",
                        (
                            f"{2 * n + i:064x}",
                            thread,
                            role,
                            role,
                            f"2026-01-02T09:00:0{i}Z",
                            text,
                            "2026-01-02",
                        ),
                    )
        self.assertFalse(new_conversations(self.ds, "chatgpt")["candidates"])
        with self.db.connect() as c:
            c.execute("INSERT INTO import_identities VALUES ('chatgpt','user','now')")
        with patch.object(self.ds, "candidates", wraps=self.ds.candidates) as candidates:
            first = new_conversations(self.ds, "chatgpt")
            self.assertEqual(candidates.call_count, 128)
            self.assertEqual(first["conversations"], 3)
            self.assertEqual(first["next_cursor"], _digest(["chatgpt", threads[127]]))
            second = new_conversations(self.ds, "chatgpt", cursor=first["next_cursor"])
            self.assertEqual(candidates.call_count, 162)
            self.assertEqual(second["conversations"], 2)
            self.assertIsNone(second["next_cursor"])
        self.assertEqual(
            [item["answer"] for item in first["candidates"] + second["candidates"]],
            [f"The {n:x} path." for n in (35, 64, 122, 128, 161)],
        )
        self.assertFalse(self.ds.training_pairs())

    def test_thread_cursor_does_not_drop_or_repeat_conversations(self):
        for n in range(28):
            self.add_thread("extra" + str(n), ["Pat", "Robin"])
        # Duplicate replies collapse within each page, but a cursor must still
        # advance past each scanned thread regardless of how many are returned.
        seen = []
        real = self.ds.candidates

        def synthetic(scope, **kwargs):
            row = real(scope, **kwargs)
            for pair in row["candidates"]:
                pair["answer"] += " " + scope["thread_id"]
            return row

        with patch.object(self.ds, "candidates", side_effect=synthetic):
            cursor = None
            for _ in range(4):
                page = new_conversations(self.ds, "instagram", cursor=cursor)
                seen.extend(e["group"] for e in page["candidates"])
                cursor = page["next_cursor"]
                if not cursor:
                    break
        self.assertIsNone(cursor)
        self.assertEqual(len(seen), 35)
        self.assertEqual(len(set(seen)), 35)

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
