"""Current approvals, conversation boundaries and repeated wording in review pages."""

import json
from unittest.mock import patch

from test_instagram_people import InstagramFixture

from jarvis import qwen4, qwen4_dataset
from jarvis.learning_dataset import LearningDataset, _digest
from jarvis.learning_review import new_conversations
from jarvis.read_snapshot import snapshot


class DiversityTests(InstagramFixture):
    def setUp(self):
        super().setUp()
        self.ds = LearningDataset(self.db)
        with self.db.connect() as db:
            db.execute("INSERT INTO import_identities VALUES ('chatgpt','user','today')")

    def conversation(self, thread, *answers):
        with self.db.connect() as db:
            for i, answer in enumerate(answers):
                for j, (role, text) in enumerate((("assistant", f"Again {i}?"), ("user", answer))):
                    index = 2 * i + j
                    db.execute(
                        """INSERT INTO import_records
                        (id,platform,kind,native_id,thread_id,title,author,role,occurred_at,content,created_at)
                        VALUES (?,'chatgpt','message','',?,'Test',?,?,?,?,?)""",
                        (
                            _digest([thread, index]),
                            thread,
                            role,
                            role,
                            f"2026-02-01T12:00:{index:02d}Z",
                            text,
                            "today",
                        ),
                    )
        return self.ds.candidates({"platform": "chatgpt", "thread_id": thread})["candidates"]

    def review(self, example, decision="approve"):
        target = example["records"][-1]
        scope = {"platform": target["platform"], "thread_id": target["thread_id"]}
        return self.ds.review_style(target["id"], example["revision"], decision, scope)

    def test_only_current_approvals_cover_groups_and_match_replies(self):
        other, approved = self.conversation("first", "Bring blue paper.", "A new option")
        self.review(approved)
        self.conversation("second", "ＢＲＩＮＧ   blue PAPER.")
        with patch.object(self.ds, "_current", wraps=self.ds._current) as current:
            page = new_conversations(self.ds, "chatgpt")
            self.assertEqual(page["already_covered"], 1)
            [repeat] = page["candidates"]
            self.assertTrue(repeat["repeated_reply"])
            self.assertEqual(new_conversations(self.ds, "chatgpt"), page)
            self.assertEqual(current.call_count, 1)
        with snapshot(self.db, "style-discovery") as (_, memo):
            self.assertNotIn("Bring blue paper", repr(memo))
        with self.db.connect() as db:
            db.execute(
                "UPDATE import_records SET metadata=? WHERE id=?",
                (json.dumps({"withdrawn": True}), approved["records"][0]["id"]),
            )
        page = new_conversations(self.ds, "chatgpt")
        self.assertEqual(page["already_covered"], 0)
        self.assertIn(other["id"], [p["id"] for p in page["candidates"]])
        self.assertTrue(all(not p["repeated_reply"] for p in page["candidates"]))
        self.assertEqual(self.ds.training_pairs(), [])

    def test_approvals_are_source_scoped_and_exclusions_are_never_repeated(self):
        self.add_thread("private", ["Alex", "Robin"])
        [sample] = self.ds.candidates({"platform": "instagram", "thread_id": "private"})[
            "candidates"
        ]
        self.review(sample)
        pending, excluded = self.conversation("private", "Try this idea", sample["answer"])
        self.review(excluded, "exclude")
        page = new_conversations(self.ds, "chatgpt")
        self.assertEqual(page["already_covered"], 0)
        [candidate] = page["candidates"]
        self.assertEqual(candidate["id"], pending["id"])
        self.assertFalse(candidate["repeated_reply"])
        self.assertEqual(new_conversations(self.ds, "instagram")["already_covered"], 1)
        self.assertEqual(len(self.ds.training_pairs()), 1)

    def test_fresh_wording_is_preferred_unless_only_a_repeat_fits(self):
        [approved] = self.conversation("first", "On my way")
        self.review(approved)
        self.conversation("second", "ON MY WAY", "Take the green train instead")
        self.assertEqual(
            new_conversations(self.ds, "chatgpt")["candidates"][0]["answer"],
            "Take the green train instead",
        )

        def lengths(model, pool, holdout):
            return {
                "limit": 64,
                "lengths": [35 if p["answer"] == "ON MY WAY" else 85 for p in pool],
            }

        with patch.object(qwen4_dataset, "trial_fit", side_effect=lengths):
            page = new_conversations(self.ds, "chatgpt", qwen4.ABLITERATED_MODEL)
        [repeat] = page["candidates"]
        self.assertTrue(repeat["repeated_reply"])
        self.assertEqual(repeat["tokens"], 35)
        self.assertEqual(repeat["state"], "pending")
        self.assertEqual(len(self.ds.training_pairs()), 1)

    def test_page_collision_prefers_a_fresh_alternative_without_tokenizer(self):
        [row] = self.conversation("approved", "Yes")
        self.review(row)
        a, b = sorted(("thread-one", "thread-two"), key=lambda t: _digest(["chatgpt", t]))
        self.conversation(a, "On my way")
        alternate = "Save a table by the window for the rest of us."
        self.conversation(b, "On my way", "Yes", alternate)
        page = new_conversations(self.ds, "chatgpt")
        self.assertEqual([r["answer"] for r in page["candidates"]], ["On my way", alternate])

    def test_grounded_examples_reserve_thread_without_claiming_owner_wording(self):
        [row] = self.conversation("source", "Some other reply")
        args = (row["records"][-1]["id"], "Some other reply", "Why?", "Because we can")
        grounded = self.ds.grounded(*args)
        self.ds.review_grounded(*args, grounded["revision"], "approve")
        self.conversation("another", "Because we can")
        page = new_conversations(self.ds, "chatgpt")
        self.assertEqual(page["already_covered"], 1)
        [candidate] = page["candidates"]
        self.assertFalse(candidate["repeated_reply"])
        self.assertNotEqual(candidate["group"], row["group"])

    def test_revoked_owner_confirmation_invalidates_coverage(self):
        [row] = self.conversation("first", "Use fresh basil")
        self.review(row)
        self.assertEqual(new_conversations(self.ds, "chatgpt")["already_covered"], 1)
        with self.db.connect() as db:
            db.execute("DELETE FROM import_identities WHERE platform='chatgpt'")
        page = new_conversations(self.ds, "chatgpt")
        self.assertEqual(page["already_covered"], 0)
        self.assertEqual(page["candidates"], [])
