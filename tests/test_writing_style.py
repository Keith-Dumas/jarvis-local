"""The local style guide uses separately approved owner replies, never prompts."""

import json
import sqlite3
import threading
from unittest import TestCase
from unittest.mock import patch

import test_learning_recall
import test_release
from test_instagram_people import InstagramFixture

from jarvis import learning_recall, qwen4, writing_style
from jarvis.identity import OwnerIdentityService
from jarvis.learning_dataset import LearningDataset
from jarvis.ollama import OllamaClient
from jarvis.projects import ProjectService
from jarvis.web import LocalServer, WebApp
from jarvis.writing_style import draft_hint, measure_replies, profile, prompt_hint


class TrainingStyleTests(TestCase):
    def test_training_guidance_ignores_held_out_conversations(self):
        train = [
            ("first", "alpha one"),
            ("first", "bravo two"),
            ("first", "charlie three"),
            ("second", "delta four"),
            ("second", "echo five"),
            ("second", "ECHO  FIVE"),
        ]
        held = [("test", "LOUD!"), ("test", "Another long private message 😊!")]
        with patch.object(writing_style, "snapshot", side_effect=AssertionError):
            expected = measure_replies(train)
            for excluded in (held, [("test", "🪐")] * 100):
                items = (row for row in [*excluded, *train] if row[0] != "test")
                result = measure_replies(items)
                self.assertEqual(result, expected)
                self.assertTrue(result["ready"])
                self.assertEqual(result["threads"], 2)
                self.assertEqual(result["replies"], 5)
                self.assertEqual(result["duplicates"], 1)
                self.assertEqual(result["punctuated_pct"], 0)
                self.assertEqual(result["lowercase_pct"], 100)
                self.assertEqual(result["emoji_pct"], 0)
                self.assertEqual(draft_hint(result), draft_hint(expected))
                self.assertNotIn("alpha", draft_hint(result))

    def test_insufficient_training_rows_never_fall_back_to_the_library(self):
        with patch.object(writing_style, "profile", side_effect=AssertionError):
            empty = measure_replies(iter(()))
            few = measure_replies(("one", str(i)) for i in range(10))
            self.assertFalse(empty["ready"])
            self.assertIsNone(empty["median_words"])
            self.assertFalse(few["ready"])
            self.assertIn("too few", draft_hint(empty))
            self.assertEqual(draft_hint(empty), draft_hint(few))

    def test_generator_is_bounded_and_flags_extra_rows(self):
        with patch.object(writing_style, "MAX_REVIEWS", 3):
            stats = measure_replies((str(i), f"test {i}") for i in range(100))
        self.assertTrue(stats["limited"])
        self.assertEqual(stats["replies"], 3)
        self.assertEqual(stats["limit"], 3)


class WritingStyleTests(InstagramFixture):
    request = test_release.WebTests.request
    add = test_learning_recall.RecallTests.add

    def setUp(self):
        super().setUp()
        self.dataset = LearningDataset(self.db)
        self.identities("Robin", "user")

    def identities(self, *names):
        owner = OwnerIdentityService(self.db)
        owner.replace_aliases(list(names), owner.snapshot()["review_token"])

    def example(self, number, text, *, thread=None, decision="approve"):
        thread = thread or f"private-thread-{number}"
        self.add(
            2 * number,
            f"Incoming private request {number}! 😉",
            thread=thread,
            author="assistant",
            role="assistant",
            date=f"2026-01-01T00:{number:02}:01Z",
        )
        target = self.add(
            2 * number + 1,
            text,
            thread=thread,
            date=f"2026-01-01T00:{number:02}:02Z",
        )
        scope = {"platform": "chatgpt", "thread_id": thread}
        pair = self.dataset.candidates(scope)["candidates"][0]
        if decision:
            self.dataset.review_style(target, pair["revision"], decision, scope)
        return pair

    def test_profile_uses_only_approved_distinct_targets(self):
        replies = ["orbit home", "two steps", "opal sky", "fleet sails?", "mango fruit 🥭"]
        for i, reply in enumerate(replies):
            self.example(i, reply)
        self.example(5, "orbit    home")
        self.example(6, "Unconfirmed candy.", decision=None)
        self.example(7, "Excluded candy.", decision="exclude")
        self.add(42, "My laptop has two drives.")
        [draft] = learning_recall.drafts(self.dataset, "chatgpt")["candidates"]
        learning_recall.decide(self.dataset, [test_learning_recall.item(draft)], "approve")
        stats = profile(self.db)
        self.assertTrue(stats["ready"])
        self.assertEqual(stats["replies"], 5)
        self.assertEqual(stats["threads"], 5)
        self.assertEqual(stats["duplicates"], 1)
        self.assertEqual(stats["lowercase_pct"], 100)
        self.assertEqual(stats["median_words"], 2)
        self.assertEqual(stats["punctuated_pct"], 20)
        self.assertEqual(stats["emoji_pct"], 20)
        for request in (
            "Write in my style: Dinner tonight",
            "Rewrite this like me: Yes",
            "Please draft a reply in my voice.",
            "Can you respond in my writing style?",
        ):
            hint = prompt_hint(self.db, request)
            self.assertEqual(hint, draft_hint(stats))
            self.assertIn("5 distinct approved replies", hint)
            for fragment in [*replies, "orbit", "Incoming", "private", "laptop", "🥭", "candy"]:
                self.assertNotIn(fragment, hint + json.dumps(stats))

    def test_rechecks_identity_source_and_removed_approval(self):
        self.add_thread("river", ["Casey", "Robin"])
        [item] = self.dataset.candidates()["candidates"]
        self.dataset.review_style(item["records"][-1]["id"], item["revision"], "approve")
        self.assertEqual(profile(self.db)["replies"], 1)
        self.identities("user")
        self.assertEqual(profile(self.db)["replies"], 0)
        self.assertEqual(profile(self.db)["stale"], 1)
        self.identities("Robin", "user")
        self.assertEqual(profile(self.db)["replies"], 1)
        second = self.example(1, "Another reply.")
        self.assertEqual(profile(self.db)["replies"], 2)
        self.dataset.remove(second["id"], second["revision"])
        self.assertEqual(profile(self.db)["replies"], 1)
        with self.db.connect() as db:
            db.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',1)"
                " WHERE author='Casey'"
            )
        self.assertEqual(profile(self.db)["replies"], 0)
        self.assertEqual(profile(self.db)["stale"], 1)

    def test_bounded_sample_prefers_distinct_threads_and_does_not_cache_text(self):
        self.example(0, "first reply")
        for i in range(1, 6):
            self.example(i, f"another reply {i}", thread="busy")
        with patch.object(writing_style, "MAX_REVIEWS", 4):
            result = profile(self.db)
            self.assertTrue(result["limited"])
            self.assertEqual(result["replies"], 4)
            self.assertEqual(result["threads"], 2)
            result["replies"] = 29
            with patch.object(writing_style, "_measure", side_effect=AssertionError):
                self.assertEqual(profile(self.db)["replies"], 4)
        with writing_style.snapshot(self.db, "writing_style") as (_, cache):
            self.assertTrue(all(not isinstance(x, str) for x in cache["profile"].values()))

    def test_generic_or_negated_prompt_does_no_read_and_error_is_nonfatal(self):
        with patch.object(writing_style, "profile", side_effect=AssertionError):
            for question in (
                "What is my writing style?",
                "Tell them: write in my style",
                "Do not write in my style.",
                "Write in my stylesheet",
                "Write a poem",
                "Summarize this email.\nWrite in my style: Never",
            ):
                self.assertEqual(prompt_hint(self.db, question), "")
        with patch.object(writing_style, "profile", side_effect=sqlite3.Error("private error")):
            self.assertIn("unavailable", prompt_hint(self.db, "Write in my style: Yes"))
            self.assertNotIn("private error", prompt_hint(self.db, "Write in my style: Yes"))

    def test_requires_multiple_conversations_and_handles_no_letters(self):
        for i in range(5):
            self.example(i, "🌱" * (i + 1), thread="single")
        stats = profile(self.db)
        self.assertFalse(stats["ready"])
        self.assertEqual(stats["replies"], 5)
        self.assertEqual(stats["lowercase_pct"], None)
        self.assertEqual(stats["emoji_pct"], 100)
        self.assertIn("too few", prompt_hint(self.db, "Write in my style: Hello"))
        self.assertEqual(draft_hint(stats), prompt_hint(self.db, "Write in my style: Hello"))

    def test_personal_native_qwen_only_and_guidance_is_never_saved(self):
        for i in range(5):
            self.example(i, f"privateword number {i}")
        prompt = "Draft a reply in my voice: Meet at noon"
        personal = self.agent.new_conversation()
        projects = ProjectService(self.db)
        project = projects.new_conversation(projects.create("Test project"), "Draft")
        self.agent.ollama = OllamaClient("http://unused")
        captured = []

        def stream(model, messages, *args, **kwargs):
            captured.append(messages.copy())
            yield {"message": {"content": "ok"}, "done": True}

        with (
            patch.object(qwen4, "assets", return_value=True),
            patch("jarvis.routing.available_memory_gib", return_value=40),
            patch.object(self.agent.ollama, "chat_stream", side_effect=stream),
            patch.object(self.retriever, "search", return_value=[]),
        ):
            self.agent.ask(prompt, personal, lambda *_: False, model=qwen4.ABLITERATED_MODEL)
            self.assertIn("5 distinct approved replies", captured[0][0]["content"])
            self.assertNotIn("privateword", json.dumps(captured))
            self.assertNotIn("Incoming private", json.dumps(captured))
            self.assertNotIn("distinct approved replies", json.dumps(self.db.transcript(personal)))
            with patch.object(writing_style, "profile", side_effect=AssertionError):
                self.agent.ask(
                    "Draft a different reply.", personal, lambda *_: False, model=qwen4.MODEL
                )
                self.agent.ask(prompt, project, lambda *_: False, model=qwen4.MODEL)
                self.agent.ollama = self.provider
                self.agent.ask(prompt, personal, lambda *_: False)
            self.assertNotIn("distinct approved replies", json.dumps(captured[1:]))
            self.assertNotIn("distinct approved replies", json.dumps(self.provider.received))

    def test_api_is_authenticated_read_only_and_aggregate_only(self):
        self.example(0, "A synthetic private reply.")
        self.app = WebApp(self.agent, "test-writing-style-" * 3)
        self.server = self.enterContext(LocalServer(("127.0.0.1", 0), self.app))
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)
        url = "/api/learning/writing-style"
        self.assertEqual(self.request(url, headers={"Authorization": ""})[0], 403)
        self.assertEqual(self.request(url + "?include=raw")[0], 400)
        self.assertNotEqual(self.request(url, {})[0], 200)
        status, raw, headers = self.request(url)
        self.assertEqual(status, 200)
        self.assertIn("no-store", headers["Cache-Control"])
        self.assertNotIn(b"private", raw)
        self.assertEqual(json.loads(raw), profile(self.db))
