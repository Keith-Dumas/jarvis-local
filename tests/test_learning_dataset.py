"""Review training examples without using real exports or loading a model."""

import json
import re
from unittest.mock import patch

import test_release

from jarvis.identity import OwnerIdentityService
from jarvis.import_service import ImportService
from jarvis.learning_dataset import MAX_SCAN, LearningDataset
from jarvis.personal_learning import PersonalLearning
from jarvis.projects import ProjectService


class LearningDatasetTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.imports = ImportService(self.settings, self.db)
        self.dataset = LearningDataset(self.db)
        self.identity = OwnerIdentityService(self.db)

    def confirm(self, names=("Robin",)):
        self.identity.replace_aliases(list(names), self.identity.snapshot()["review_token"])

    def messages(self, filename, thread, turns):
        export = self.settings.inbox / f"instagram-{filename}.json"
        export.write_text(
            json.dumps(
                {
                    "thread_path": thread,
                    "participants": [{"name": name} for name in sorted({t[0] for t in turns})],
                    "messages": [
                        {
                            "sender_name": name,
                            "timestamp_ms": 1700000000000 + delta * 1000,
                            "content": content,
                        }
                        for name, delta, content in turns
                    ],
                }
            )
        )
        return self.imports.import_path(export)["id"]

    def change(self, record_id, content=None, withdraw=False):
        with self.db.connect() as connection:
            if content is not None:
                connection.execute(
                    "UPDATE import_records SET content=? WHERE id=?", (content, record_id)
                )
            if withdraw:
                connection.execute(
                    "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',1) WHERE id=?",
                    (record_id,),
                )

    def decide(self, pair, decision="approve", scope=None):
        return self.dataset.review_style(
            pair["records"][-1]["id"], pair["revision"], decision, scope
        )

    def test_approved_owner_reply_revalidates_identity_text_and_scope(self):
        src = self.messages(
            "style",
            "lamp",
            [
                ("Casey", 1, "Do you have five minutes?"),
                ("Robin", 2, "Yep. On my way."),
                ("Casey", 3, "Thanks!"),
            ],
        )
        scope = {"platform": "instagram", "author": "Robin", "import_id": src}
        self.assertEqual(self.dataset.candidates(scope)["exclusions"], {"sender_unconfirmed": 1})
        self.confirm()
        [pair] = self.dataset.candidates(scope)["candidates"]
        self.assertEqual(
            (pair["question"], pair["answer"]), ("Do you have five minutes?", "Yep. On my way.")
        )
        self.assertEqual([record["author"] for record in pair["records"]], ["Casey", "Robin"])
        self.assertEqual(self.dataset.training_pairs(), [])
        self.assertEqual(self.decide(pair, scope=scope)["state"], "approved")
        [approved] = self.dataset.training_pairs(ids=[pair["id"]])
        self.assertEqual(
            approved, {key: pair[key] for key in ("id", "group", "question", "answer")}
        )
        self.assertEqual(self.dataset.accounts()["owner_aliases"], ["Robin"])
        self.confirm(())
        self.assertEqual(self.dataset.reviewed()["examples"][0]["state"], "stale")
        self.assertEqual(self.dataset.training_pairs(), [])
        self.confirm()
        self.change(pair["records"][-1]["id"], "I will be five minutes late.")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.decide(pair, scope=scope)
        self.assertEqual(self.dataset.training_pairs(ids=[pair["id"]]), [])
        self.assertTrue(self.dataset.remove(pair["id"], pair["revision"])["removed"])

    def test_pagination_and_deduplication_keep_conversations_in_groups(self):
        self.confirm()
        for index, thread in enumerate(("one", "two", "three")):
            self.messages(
                str(index),
                thread,
                [
                    ("Casey", 1, "Where are you?"),
                    ("Robin", 2, "At the skating rink."),
                    ("Casey", 3, "What time will you leave?"),
                    ("Robin", 4, "I will head out at seven."),
                ],
            )
        scope = {"platform": "instagram", "author": "Robin"}
        first = self.dataset.candidates(scope)
        self.assertEqual(first["exclusions"], {"duplicate": 4})
        self.assertEqual(len(first["candidates"]), 2)
        cursor, reviewed = None, []
        while True:
            page = self.dataset.candidates(scope, limit=1, cursor=cursor)
            for pair in page["candidates"]:
                self.decide(pair, scope=scope)
                reviewed.append(pair)
            cursor = page["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(len(reviewed), 6)
        self.assertEqual(len({p["group"] for p in reviewed}), 3)
        self.assertEqual(len(self.dataset.training_pairs()), 2)
        after = self.dataset.reviewed(limit=1)["next_cursor"]
        self.assertNotEqual(
            self.dataset.reviewed(limit=1, cursor=after)["examples"][0]["id"], after
        )
        with self.assertRaisesRegex(ValueError, "cursor"):
            self.dataset.candidates({"platform": "documents"}, cursor="invalid")

    def test_rejects_ambiguous_adjacency_secrets_and_unreadable_sources(self):
        self.confirm()
        self.messages(
            "sensitive",
            "token",
            [
                ("Casey", 1, "Did you record the credentials?"),
                ("Robin", 2, "password=trailride"),
            ],
        )
        self.messages(
            "time",
            "tie",
            [
                ("Casey", 1, "What is your schedule?"),
                ("Sam", 1, "What happened yesterday?"),
                ("Robin", 2, "Tied timestamp cannot establish prompt."),
            ],
        )
        self.messages(
            "attachment",
            "file",
            [
                ("Casey", 1, ""),
                ("Robin", 2, "I have no idea what this is."),
            ],
        )
        page = self.dataset.candidates({"platform": "instagram", "author": "Robin"})
        self.assertEqual(page["candidates"], [])
        self.assertEqual(page["exclusions"], {"no_text": 1, "no_context": 1, "possible_secret": 1})

    def test_credential_assignments_in_prompts_or_replies_are_ineligible(self):
        samples = [
            "My password is fictitious",
            'password: "sample"',
            "passcode=000001",
            "API key IS example",
            '{"client_secret": "sample"}',
            "passphrase: !x",
        ]
        self.confirm()
        for i, text in enumerate(samples):
            question, answer = (text, "Okay") if i % 2 else ("What is it?", text)
            self.messages(str(i), f"thread-{i}", [("Casey", 1, question), ("Robin", 2, answer)])
        page = self.dataset.candidates({"platform": "instagram", "author": "Robin"})
        self.assertEqual(page["candidates"], [])
        self.assertEqual(page["exclusions"], {"possible_secret": len(samples)})

    def test_sensitive_text_in_older_approvals_and_rated_chat_is_rechecked(self):
        self.confirm()
        scope = {"platform": "instagram", "author": "Robin"}
        self.messages(
            "old", "old", [("Casey", 1, "What is it?"), ("Robin", 2, "My password is example")]
        )
        # Simulate an approval created before the natural-language filter.
        with patch("jarvis.learning_dataset.SENSITIVE", re.compile(r"(?!)")):
            [pair] = self.dataset.candidates(scope)["candidates"]
            self.decide(pair, scope=scope)
            self.assertEqual(len(self.dataset.training_pairs()), 1)
        self.assertEqual(self.dataset.training_pairs(ids=[pair["id"]]), [])
        self.assertEqual(self.dataset.reviewed()["examples"][0]["state"], "stale")
        for text in ("My password is example", "My password manager is offline"):
            conversation = self.db.create_conversation("Test")
            turn = self.db.start_turn(conversation, {}, [])
            self.db.add_message(conversation, "user", text, turn_id=turn)
            self.db.add_message(conversation, "assistant", "Okay", {"rating": "good"}, turn_id=turn)
            self.db.finish_turn(turn, "complete")
        [safe] = PersonalLearning(self.settings, self.db).preview()["pairs"]
        self.assertEqual(safe["question"], "My password manager is offline")

    def test_exact_thread_pages_newest_first_and_retains_scope_on_review(self):
        self.confirm()
        for thread in ("oak", "pine"):
            self.messages(
                thread,
                thread,
                [
                    ("Casey", 3, "Where are you?"),
                    ("Robin", 4, "At the station."),
                    ("Casey", 1, "Still going?"),
                    ("Robin", 2, "On my way."),
                ],
            )
        scope = {"platform": "instagram", "thread_id": "oak", "author": "Robin"}
        other = {**scope, "thread_id": "pine"}
        page = self.dataset.candidates(scope, limit=1)
        [latest] = page["candidates"]
        self.assertEqual(latest["answer"], "At the station.")
        self.assertTrue(all(record["thread_id"] == "oak" for record in latest["records"]))
        cursor = page["next_cursor"]
        self.assertTrue(cursor)
        with self.assertRaisesRegex(ValueError, "cursor"):
            self.dataset.candidates(other, cursor=cursor)
        with self.assertRaisesRegex(ValueError, "outside"):
            self.decide(latest, scope=other)
        with self.assertRaisesRegex(ValueError, "platform"):
            self.dataset.candidates({"thread_id": "oak"})
        for bad in ("", " ", "oak\x00", "x" * 501):
            with self.assertRaises(ValueError):
                self.dataset.candidates({**scope, "thread_id": bad})
        self.decide(latest, scope=scope)
        page = self.dataset.candidates(scope, limit=1, cursor=cursor)
        [earlier] = page["candidates"]
        self.assertEqual(earlier["answer"], "On my way.")
        self.assertIsNone(page["next_cursor"])
        self.decide(earlier, scope=scope)
        with self.db.connect() as connection:
            connection.execute("BEGIN")
            checks = []
            connection.set_trace_callback(checks.append)
            self.assertEqual(len(self.dataset.training_pairs(connection=connection)), 2)
            self.assertEqual(sum("SELECT 1 FROM import_records r INDEXED" in s for s in checks), 1)

    def test_unavailable_account_only_supplies_context_in_explicit_thread(self):
        self.confirm()
        for thread in ("first", "second"):
            self.messages(
                thread,
                thread,
                [("Instagram User", 1, "Where now?"), ("Robin", 2, f"Take the {thread} exit.")],
            )
        unscoped = {"platform": "instagram", "author": "Robin"}
        scope = {**unscoped, "thread_id": "first"}
        self.assertEqual(self.dataset.candidates(unscoped)["exclusions"], {"ambiguous_sender": 2})
        [pair] = self.dataset.candidates(scope)["candidates"]
        self.assertEqual(pair["answer"], "Take the first exit.")
        with self.assertRaisesRegex(ValueError, "identifiable"):
            self.decide(pair, scope=unscoped)
        self.decide(pair, scope=scope)
        self.assertEqual(len(self.dataset.training_pairs()), 1)
        self.messages("new", "first", [("Sam", 3, "A third sender joined.")])
        self.assertEqual(self.dataset.reviewed()["examples"][0]["state"], "stale")
        self.assertEqual(self.dataset.training_pairs(), [])
        self.confirm(("Instagram User",))
        self.messages(
            "third",
            "third",
            [("Casey", 1, "Ready?"), ("Instagram User", 2, "Let's go.")],
        )
        page = self.dataset.candidates({"platform": "instagram", "thread_id": "third"})
        self.assertEqual(page["candidates"], [])
        self.assertEqual(page["exclusions"]["ambiguous_sender"], 1)

    def test_generic_labels_and_owner_alias_conflicts_do_not_form_training_pairs(self):
        self.confirm(("Robin", "K"))
        for index, label in enumerate(("Instagrammer", "Deleted User", "Deleted account", " ")):
            thread = f"unknown-{index}"
            self.messages(thread, thread, [(label, 1, "Ready?"), ("Robin", 2, "In a minute.")])
            page = self.dataset.candidates({"platform": "instagram", "thread_id": thread})
            self.assertEqual(page["candidates"], [])
        src = self.messages("pair", "crowd", [("Casey", 3, "What time?"), ("Robin", 4, "At five.")])
        scope = {"platform": "instagram", "author": "Robin", "import_id": src}
        [pair] = self.dataset.candidates(scope)["candidates"]
        self.decide(pair, scope=scope)
        self.messages("alias", "crowd", [("K", 1, "Earlier conversation.")])
        self.assertEqual(self.dataset.candidates(scope)["exclusions"], {"ambiguous_thread": 1})
        self.assertEqual(self.dataset.training_pairs(), [])
        with self.db.connect() as c:
            c.execute("UPDATE import_records SET metadata='{\"withdrawn\":true}' WHERE author='K'")
        self.assertEqual(len(self.dataset.training_pairs()), 1)

    def test_pair_requires_one_common_archive_even_with_matching_thread_id(self):
        self.confirm()
        turns = [("Casey", 1, "Do you have a ticket?"), ("Robin", 2, "Just bought one.")]
        self.messages("one", "matching", turns[:1])
        self.messages("two", "matching", turns[1:])
        scope = {"platform": "instagram", "author": "Robin", "thread_id": "matching"}
        self.assertEqual(self.dataset.candidates(scope)["exclusions"], {"different_archive": 1})
        common = self.messages("both", "matching", turns)
        [pair] = self.dataset.candidates(scope)["candidates"]
        self.decide(pair, scope=scope)
        with self.db.connect() as c:
            c.execute("DELETE FROM record_origins WHERE import_id=?", (common,))
        self.assertEqual(self.dataset.reviewed()["examples"][0]["state"], "stale")
        self.assertEqual(self.dataset.training_pairs(), [])

    def test_two_speaker_check_looks_past_the_candidate_page(self):
        self.confirm()
        turns = [("Casey", i, f"Question {i}") for i in range(1, MAX_SCAN + 2)]
        turns.append(("Robin", MAX_SCAN + 2, "My reply"))
        self.messages("many", "many", turns)
        scope = {"platform": "instagram", "thread_id": "many"}
        page = self.dataset.candidates(scope)
        self.assertEqual(page["scanned"], MAX_SCAN)
        self.assertEqual(len(page["candidates"]), 1)
        self.assertTrue(page["next_cursor"])
        self.messages("earlier", "many", [("Third", 0, "Before the current page")])
        page = self.dataset.candidates(scope)
        self.assertFalse(page["candidates"])
        self.assertEqual(page["exclusions"]["ambiguous_thread"], 1)

    def test_six_hour_boundary_events_and_profile_metadata(self):
        self.confirm()
        turns = [
            ("Casey", 0, "Did you hear from Sam?"),
            ("Robin", 21600, "I think Sam sent an attachment."),
            ("Casey", 21601, "Are you still there?"),
            ("Robin", 43202, "I just got back."),
            ("Casey", 43203, "Liked a message"),
            ("Robin", 43204, "Saw it."),
            ("Casey", 43205, "Ready?"),
            ("Robin", 43206, "Reacted 🌞 to your message"),
            ("Casey", 43207, "Which attachment?"),
            ("Robin", 43208, "Robin sent an attachment."),
            ("Casey", 43209, "Which profile?"),
            ("Robin", 43210, "Preview text"),
        ]
        self.messages("filtered", "events", turns)
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET metadata='{\"profile_share\":true}' "
                "WHERE content='Preview text'"
            )
        scope = {"platform": "instagram", "author": "Robin"}
        page = self.dataset.candidates(scope)
        [valid] = page["candidates"]
        self.assertEqual(valid["answer"], "I think Sam sent an attachment.")
        self.assertEqual(page["exclusions"], {"long_gap": 1, "export_event": 4})
        self.decide(valid, scope=scope)
        with self.db.connect() as c:
            c.execute(
                'UPDATE import_records SET metadata=\'{"profile_share_username":"peer"}\' '
                "WHERE id=?",
                (valid["records"][-1]["id"],),
            )
        self.assertEqual(self.dataset.training_pairs(), [])

    def test_grounded_example_uses_exact_source_and_supports_exclusion(self):
        file = self.settings.inbox / "training-note.md"
        file.write_text("# Tram\n\nThe green tram departs at nine on Saturday.")
        result = self.imports.import_path(file)
        record = self.imports.store.records(result["id"], kind="document")["records"][0]["id"]
        quote = "The green tram departs at nine"
        question = "When does the green tram leave?"
        answer = "It leaves at nine."
        with self.assertRaisesRegex(ValueError, "exact quote"):
            self.dataset.grounded(record, "made up excerpt", question, answer)
        example = self.dataset.grounded(record, quote, question, answer)
        self.dataset.review_grounded(
            record, quote, question, answer, example["revision"], "exclude"
        )
        self.assertEqual(self.dataset.training_pairs(), [])
        self.assertTrue(all("answer" not in row for row in self.dataset.reviewed()["examples"]))
        self.dataset.review_grounded(
            record, quote, question, answer, example["revision"], "approve"
        )
        [training] = self.dataset.training_pairs()
        self.assertIn(quote, training["question"])
        self.assertEqual(training["answer"], answer)
        self.change(record, withdraw=True)
        self.assertEqual(self.dataset.training_pairs(), [])
        self.assertEqual(self.dataset.reviewed()["examples"][0]["state"], "stale")

    def test_project_scope_requires_both_context_and_reply(self):
        self.confirm()
        batch = self.messages(
            "scope",
            "pin-test",
            [
                ("Casey", 1, "Shall I bring the train tickets?"),
                ("Robin", 2, "I have them already."),
            ],
        )
        project_service = ProjectService(self.db)
        project = project_service.create("Handoff fixture")
        scope = {"project_id": project}
        [pair] = self.dataset.candidates({"import_id": batch})["candidates"]
        previous, target = pair["records"]
        project_service.pin(project, target["id"])
        self.assertEqual(self.dataset.candidates(scope)["exclusions"], {"source_unavailable": 1})
        project_service.pin(project, previous["id"])
        [candidate] = self.dataset.candidates(scope)["candidates"]
        self.decide(candidate, scope=scope)
        self.assertEqual(len(self.dataset.training_pairs()), 1)
        project_service.pin(project, previous["id"], remove=True)
        self.assertEqual(self.dataset.training_pairs(), [])

    def test_chatgpt_role_alone_does_not_approve_voice_training(self):
        with self.db.connect() as connection:
            rows = [
                ("a" * 64, "assistant", "assistant", "2026-01-01T00:00:01+00:00", "Want notes?"),
                ("b" * 64, "user", "user", "2026-01-01T00:00:02+00:00", "Yes, please."),
            ]
            for id, author, role, time, content in rows:
                connection.execute(
                    "INSERT INTO import_records(id,platform,kind,native_id,thread_id,title,author,role,occurred_at,content,created_at)"
                    " VALUES (?,'chatgpt','message','','fixture','',?,?,?,?,?)",
                    (id, author, role, time, content, time),
                )
        self.assertEqual(self.dataset.candidates()["candidates"], [])
        self.confirm(("user",))
        self.assertEqual(self.dataset.candidates()["candidates"][0]["answer"], "Yes, please.")
