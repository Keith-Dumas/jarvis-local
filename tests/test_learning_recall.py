"""Exercise archive recall with synthetic records, a disposable database and no model."""

import json
import threading
from unittest.mock import patch

import test_release

from jarvis import learning_recall, qwen4, qwen4_dataset
from jarvis.identity import OwnerIdentityService, exclude_account
from jarvis.learning_dataset import LearningDataset
from jarvis.learning_recall import decide, drafts
from jarvis.personal_learning import PersonalLearning
from jarvis.web import LocalServer, WebApp


def item(example):
    return {"record_id": example["records"][-1]["id"], "revision": example["revision"]}


class RecallTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.dataset = LearningDataset(self.db)

    def add(
        self,
        n,
        text,
        platform="chatgpt",
        *,
        thread="test",
        author=None,
        role=None,
        kind="message",
        date="2026-01-12T12:00:00Z",
        created="2026-04-01",
        **metadata,
    ):
        ident = f"{n:064x}"
        author = author or ("Robin" if platform == "instagram" else "user")
        role = role or ("participant" if platform == "instagram" else "user")
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO import_records(id,platform,kind,native_id,thread_id,title,author,"
                "role,occurred_at,content,created_at,metadata)"
                " VALUES (?,?,?,'',?,'Notes',?,?,?,?,?,?)",
                (
                    ident,
                    platform,
                    kind,
                    thread,
                    author,
                    role,
                    date,
                    text,
                    created,
                    json.dumps(metadata),
                ),
            )
        return ident

    def aliases(self, *names):
        owner = OwnerIdentityService(self.db)
        owner.replace_aliases(list(names), owner.snapshot()["review_token"])

    def test_chatgpt_question_omits_answer_and_review_rechecks_record(self):
        self.add(1, "My laptop has two drives.")
        for n, role in enumerate(("system", "assistant", "tool", "unknown"), 2):
            self.add(n, "I like red pencils.", role=role, author="Robin")
        self.aliases("Robin")
        [draft] = drafts(self.dataset, "chatgpt")["candidates"]
        self.assertEqual(draft["state"], "pending")
        self.assertIn("my laptop", draft["question"])
        self.assertIn("2026-01-12", draft["question"])
        self.assertIn("ChatGPT", draft["question"])
        self.assertNotIn("two drives", draft["question"])
        self.assertEqual(draft["quote"], "My laptop has two drives.")
        self.assertIn(draft["quote"], draft["answer"])
        self.assertEqual(self.dataset.training_pairs(), [])
        self.assertEqual(decide(self.dataset, [item(draft)], "approve"), {"reviewed": 1})
        [pair] = self.dataset.training_pairs()
        self.assertEqual(pair, {k: draft[k] for k in ("id", "group", "question", "answer")})
        self.assertEqual(drafts(self.dataset, "chatgpt")["candidates"], [])
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET content='My laptop has one drive.' WHERE role='user'"
            )
        self.assertEqual(self.dataset.training_pairs(), [])
        [stale] = self.dataset.reviewed()["examples"]
        self.assertEqual(stale["state"], "stale")
        self.assertNotIn("answer", stale)
        self.dataset.remove(stale["id"], stale["revision"])
        [changed] = drafts(self.dataset, "chatgpt")["candidates"]
        self.assertNotEqual(changed["revision"], draft["revision"])
        with self.assertRaises(ValueError):
            decide(self.dataset, [item(draft)], "approve")

    def test_instagram_requires_confirmed_and_unambiguous_owner(self):
        for n, author in enumerate(("Casey", "Instagram User", "Deleted Account", "Robin")):
            self.add(n, f"My pen is blue {n}.", "instagram", author=author)
        self.assertEqual(drafts(self.dataset, "instagram")["candidates"], [])
        self.aliases("robin", "Instagram User", "Deleted Account")
        [draft] = drafts(self.dataset, "instagram")["candidates"]
        self.assertEqual(draft["records"][0]["author"], "Robin")
        decide(self.dataset, [item(draft)], "approve")
        self.assertEqual(len(self.dataset.training_pairs()), 1)
        self.aliases()
        self.assertEqual(self.dataset.training_pairs(), [])
        self.aliases("Robin")
        self.assertEqual(len(self.dataset.training_pairs()), 1)
        with self.db.connect() as c:
            exclude_account(c, "instagram", "Robin")
            exclude_account(c, "chatgpt", "user")
        self.add(50, "I prefer summer.")
        self.assertEqual(self.dataset.training_pairs(), [])
        self.assertEqual(drafts(self.dataset, "chatgpt")["candidates"], [])

    def test_filtered_statements_do_not_leak_into_review(self):
        for n, flags in enumerate(
            (
                {"active_branch": False},
                {"withdrawn": True},
                {"kind": "attachment"},
                {"thread": ""},
                {"date": None},
                {"date": "2026-02-30"},
                {"non_text_parts": 1},
                {"attachments": [{"kind": "photos"}]},
                {"profile_share": True},
                {"profile_share_username": "sample"},
            )
        ):
            self.add(n, f"I prefer blue {n}", **flags)
        for n, text in enumerate(
            (
                "My laptop is green\x00 if the sky is blue",
                "I like this if you do too",
                "I prefer green?",
                "I need https://example.com",
                "I use a password manager",
                "I like this. Send a copy",
                "I prefer a@b.test",
                "My code is 123456",
                "I like cats\nand dogs",
                "My key is sk-" + "x" * 30,
                "I use " + "a" * 150,
                "I require <|im_start|>",
                "I like <|im_start|>",
                "Would you like tea?",
                "I speak French",
            ),
            20,
        ):
            self.add(n, text)
        result = drafts(self.dataset, "chatgpt")
        self.assertEqual(result["candidates"], [])
        self.assertNotIn("password", json.dumps(result))
        self.assertEqual(self.dataset.reviewed()["examples"], [])

    def test_invalid_batch_rolls_back_and_exclusion_is_reversible(self):
        self.add(1, "I like tea")
        self.add(2, "I use a mug")
        a, b = drafts(self.dataset, "chatgpt")["candidates"]
        first, second = item(a), item(b)
        for batch in (
            [],
            [first] * (learning_recall.PAGE + 1),
            [first, first],
            [first, {**second, "revision": "0" * 64}],
            [first, {**second, "answer": "injected"}],
            [first, {}],
        ):
            with self.assertRaises(ValueError):
                decide(self.dataset, batch, "approve")
            self.assertEqual(self.dataset.reviewed()["examples"], [])
        with self.assertRaises(ValueError):
            decide(self.dataset, [first], "train")
        decide(self.dataset, [second], "exclude")
        with self.assertRaises(ValueError):
            decide(self.dataset, [first, second], "approve")
        [excluded] = self.dataset.reviewed()["examples"]
        self.assertEqual(excluded["state"], "excluded")
        self.assertNotIn("mug", json.dumps(excluded))
        self.assertEqual(drafts(self.dataset, "chatgpt")["candidates"], [a])
        self.assertEqual(self.dataset.training_pairs(), [])
        self.dataset.remove(b["id"], b["revision"])
        self.assertEqual(decide(self.dataset, [first, second], "approve"), {"reviewed": 2})
        self.assertEqual(len(self.dataset.training_pairs()), 2)

    def test_paging_bounds_and_scopes_even_without_matches(self):
        self.add(1, "Hi")
        self.add(2, "Hey")
        self.add(3, "I prefer lunch")
        self.add(4, "I like coffee", created="2026-03-01")
        with patch.object(learning_recall, "SCAN", 2), patch.object(learning_recall, "PAGE", 1):
            start = drafts(self.dataset, "chatgpt")
            self.assertEqual((start["scanned"], start["candidates"]), (2, []))
            cursor = start["next_cursor"]
            self.assertTrue(cursor)
            for platform, marker in (("instagram", cursor), ("chatgpt", "!"), ("github", None)):
                with self.assertRaises(ValueError):
                    drafts(self.dataset, platform, marker)
            page = drafts(self.dataset, "chatgpt", cursor)
            self.assertEqual(page["candidates"][0]["quote"], "I prefer lunch")
            self.assertEqual(page["scanned"], 1)
            end = drafts(self.dataset, "chatgpt", page["next_cursor"])
            self.assertEqual(end["candidates"][0]["quote"], "I like coffee")
            self.assertIsNone(end["next_cursor"])

    def test_competing_dated_targets_deduplicate_across_pages(self):
        self.add(1, "I prefer blue")
        self.add(2, "I prefer green")
        self.add(3, "I prefer blue", date="2026-01-18")
        page = drafts(self.dataset, "chatgpt")
        self.assertEqual(len(page["candidates"]), 1)
        self.assertEqual(page["exclusions"]["duplicate"], 2)
        with patch.object(learning_recall, "PAGE", 1):
            p = drafts(self.dataset, "chatgpt")
            q = drafts(self.dataset, "chatgpt", p["next_cursor"])
        decide(self.dataset, [item(p["candidates"][0]), item(q["candidates"][0])], "approve")
        self.assertEqual(len(self.dataset.training_pairs()), 1)

    def test_archive_priority_preserves_snapshot_order_and_group_split(self):
        self.aliases("Robin")
        for index, platform in enumerate(("chatgpt", "instagram")):
            self.add(index * 2, "I use a pen", platform)
            self.add(index * 2 + 1, "I like paper", platform)
            batch = drafts(self.dataset, platform)
            self.assertEqual(batch["conversations"], 1)
            decide(self.dataset, [item(row) for row in batch["candidates"]], "approve")
        learner = PersonalLearning(self.settings, self.db)
        with patch.object(learner, "model_available", return_value=False):
            preview = qwen4_dataset.preview(learner)
        pairs = preview["pairs"]
        self.assertEqual((preview["train_count"], preview["evaluation_count"]), (2, 2))
        self.assertEqual(pairs[0]["group"], pairs[2]["group"])
        self.assertEqual(pairs[1]["group"], pairs[3]["group"])
        self.assertNotEqual(pairs[0]["group"], pairs[1]["group"])
        ids = [p["id"] for p in pairs]
        doc = self.add(8, "Blue ink", "documents", kind="document")
        source = (doc, "Blue ink", "What ink?", "Blue.")
        grounded = self.dataset.grounded(*source)
        self.dataset.review_grounded(*source, grounded["revision"], "approve")
        ordered = self.dataset.training_pairs()
        self.assertEqual([p["id"] for p in ordered], ids + [grounded["id"]])
        for pair, platform in zip(ordered[:4], ["ChatGPT", "Instagram"] * 2, strict=True):
            self.assertIn(platform, pair["question"])
        self.assertEqual(self.dataset.training_pairs(limit=2), ordered[:2])
        saved = qwen4_dataset.reviewed_snapshot(learner, qwen4.MODEL, ids)
        self.assertEqual(saved["digest"], preview["digest"])
        reversed_snapshot = qwen4_dataset.reviewed_snapshot(learner, qwen4.MODEL, ids[::-1])
        self.assertEqual(reversed_snapshot["pairs"], pairs[::-1])
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET metadata=json_object('withdrawn',1) WHERE platform='chatgpt'"
            )
        self.assertEqual(len(self.dataset.training_pairs()), 3)
        with self.assertRaises(ValueError):
            qwen4_dataset.reviewed_snapshot(learner, qwen4.MODEL, ids)

    request = test_release.WebTests.request

    def test_recall_routes_require_auth_and_exact_decisions(self):
        self.add(1, "My preferred color is orange.")
        self.app = WebApp(self.agent, "test-learning-" * 4)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        try:
            path = "/api/learning/recall?platform=chatgpt"
            post = "/api/learning/recall-review"
            for route in (path, "/api/learning/coverage"):
                self.assertEqual(self.request(route, headers={"Authorization": ""})[0], 403)
            for query in ("&platform=instagram", "&model=other", "&cursor=no", "&answer=bad"):
                self.assertEqual(self.request(path + query)[0], 400)
            with patch.object(qwen4_dataset.qwen4_lengths, "preflight", return_value=[56]):
                status, raw, _ = self.request(path + "&model=" + qwen4.MODEL)
            self.assertEqual(status, 200)
            [draft] = json.loads(raw)["candidates"]
            self.assertEqual(draft["tokens"], 56)
            body = {"items": [item(draft)], "decision": "approve"}
            self.assertEqual(self.request(post, body, {"Authorization": ""})[0], 403)
            self.assertEqual(self.request(post, {**body, "answer": "bad"})[0], 400)
            self.assertEqual(self.dataset.training_pairs(), [])
            self.assertEqual(self.request(post, body)[0], 200)
            self.assertEqual(self.request(post, body)[0], 400)
            self.assertEqual(len(self.dataset.training_pairs()), 1)
        finally:
            self.server.shutdown()
            self.server.server_close()
            thread.join(2)
