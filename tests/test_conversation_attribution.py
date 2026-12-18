"""Imported usernames remain separate speakers within explicit conversation scopes."""

import json
from threading import Event
from unittest.mock import patch

import test_release

from jarvis.import_service import ImportService
from jarvis.knowledge import conversation_attribution
from jarvis.memory_discovery import MemoryDiscovery
from jarvis.projects import ProjectService


class ConversationAttributionTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.imports = ImportService(self.settings, self.db)
        self.first = self.meta_export("first", ["Robin", "summercloud", "Avery"])
        self.first_import = self.imports.import_path(self.first)

    def meta_export(self, thread, senders, *, platform="instagram", participants=None):
        path = self.root / f"{platform}-{thread}.json"
        path.write_text(
            json.dumps(
                {
                    "title": "A shared conversation title",
                    "thread_path": thread,
                    "participants": [
                        {"name": name}
                        for name in (participants if participants is not None else senders)
                    ],
                    "messages": [
                        {
                            "sender_name": sender,
                            "timestamp_ms": 1700000000000 + index * 1000,
                            "content": f"AttributionFixture {thread} statement {index}.",
                        }
                        for index, sender in enumerate(senders)
                    ],
                }
            )
        )
        return path

    def records(self, thread="first", platform="instagram"):
        with self.db.connect() as c:
            return [
                dict(row)
                for row in c.execute(
                    "SELECT * FROM import_records WHERE platform=? AND thread_id=? "
                    "ORDER BY occurred_at,id",
                    (platform, thread),
                )
            ]

    def roster(self, thread="first", platform="instagram", project_id=None):
        return conversation_attribution(self.db, platform, thread, project_id=project_id)

    @staticmethod
    def senders(conversation):
        return {item["author"]: item["is_self"] for item in conversation["observed_senders"]}

    def evidence_snapshot(self):
        with self.db.connect() as c:
            return {
                table: [tuple(row) for row in c.execute("SELECT * FROM " + table + " ORDER BY 1,2")]
                for table in ("import_records", "record_origins", "documents", "chunks")
            }

    def test_messages_keep_original_usernames_and_observed_roster(self):
        rows = self.records()
        self.assertEqual([row["author"] for row in rows], ["Robin", "summercloud", "Avery"])
        conversation = self.roster()
        self.assertEqual(conversation["platform"], "instagram")
        self.assertEqual(conversation["thread_id"], "first")
        self.assertEqual(conversation["roster_basis"], "observed_message_senders")
        self.assertFalse(conversation["has_more"])
        self.assertEqual(
            self.senders(conversation), {"Robin": False, "summercloud": False, "Avery": False}
        )
        for row in rows:
            record = self.imports.store.record(row["id"])
            self.assertEqual(record["author"], row["author"])
            self.assertEqual(record["conversation"], conversation)
            self.assertIs(record["author_is_self"], False)

    def test_thread_ids_separate_same_title_and_participant_names(self):
        other = self.meta_export("second", ["Robin", "summercloud", "Avery"])
        self.imports.import_path(other)
        one, two = self.roster(), self.roster("second")
        self.assertEqual(self.senders(one), self.senders(two))
        self.assertNotEqual(one["thread_id"], two["thread_id"])
        first_ids = {row["id"] for row in self.records()}
        second_ids = {row["id"] for row in self.records("second")}
        self.assertTrue(first_ids.isdisjoint(second_ids))
        results = self.retriever.search(
            "AttributionFixture",
            filters={"platform": "instagram", "thread_id": "first"},
            semantic=False,
        )
        self.assertEqual({item["record_id"] for item in results}, first_ids)
        self.assertTrue(all(item["conversation"] == one for item in results))
        self.assertTrue(
            all(
                neighbor["thread_id"] == "first" for item in results for neighbor in item["context"]
            )
        )

    def test_read_time_attribution_and_retry_preserve_records_origins_and_ids(self):
        before = self.evidence_snapshot()
        self.roster()
        for row in self.records():
            self.imports.store.record(row["id"])
        self.retriever.search("AttributionFixture", semantic=False)
        self.assertEqual(self.evidence_snapshot(), before)
        result = self.imports.retry(self.first_import["id"])
        self.assertEqual(result["report"]["new_records"], 0)
        self.assertEqual(result["report"]["duplicates"], 3)
        self.assertEqual(self.evidence_snapshot(), before)

    def test_exact_platform_and_username_confirmation_does_not_merge_names(self):
        self.imports.import_path(
            self.meta_export("case", ["Robin", "robin", "summercloud", "Avery"])
        )
        self.imports.import_path(
            self.meta_export("first", ["Robin", "ForeignSender"], platform="meta")
        )
        self.imports.store.identify("instagram", "Robin")
        self.assertEqual(
            self.senders(self.roster("case")),
            {"Robin": True, "robin": False, "summercloud": False, "Avery": False},
        )
        self.assertEqual(
            self.senders(self.roster(platform="meta")), {"Robin": False, "ForeignSender": False}
        )
        self.assertNotIn("ForeignSender", self.senders(self.roster()))
        for row in self.records("case"):
            record = self.imports.store.record(row["id"])
            self.assertIs(record["author_is_self"], row["author"] == "Robin")

    def test_silent_declared_participants_are_not_invented_as_observed_senders(self):
        self.imports.import_path(
            self.meta_export("silent", ["Robin"], participants=["Robin", "SilentMember"])
        )
        self.assertEqual(self.senders(self.roster("silent")), {"Robin": False})
        self.assertEqual(self.roster("silent")["roster_basis"], "observed_message_senders")

    def test_withdrawn_inactive_and_out_of_project_senders_are_excluded(self):
        rows = self.records()
        projects = ProjectService(self.db)
        project_id = projects.create("Only Robin's source")
        projects.pin(project_id, rows[0]["id"])
        self.assertEqual(self.senders(self.roster(project_id=project_id)), {"Robin": False})
        result = self.retriever.search(
            "AttributionFixture", filters={"project_id": project_id}, semantic=False
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(self.senders(result[0]["conversation"]), {"Robin": False})
        self.assertEqual(result[0]["context"], [])
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',json('true')) WHERE id=?",
                (rows[1]["id"],),
            )
            c.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.active_branch',json('false')) WHERE id=?",
                (rows[2]["id"],),
            )
        self.assertEqual(self.senders(self.roster()), {"Robin": False})
        result = self.retriever.search("AttributionFixture", semantic=False)
        self.assertEqual(len(result), 1)
        self.assertEqual(self.senders(result[0]["conversation"]), {"Robin": False})

    def test_roster_caps_fifty_unique_senders_and_reports_more(self):
        self.imports.import_path(
            self.meta_export("large", [f"Sender {index:03}" for index in range(51)])
        )
        conversation = self.roster("large")
        self.assertEqual(len(conversation["observed_senders"]), 50)
        self.assertEqual(len(self.senders(conversation)), 50)
        self.assertTrue(conversation["has_more"])
        self.assertTrue(
            set(self.senders(conversation)) <= {f"Sender {index:03}" for index in range(51)}
        )
        self.assertEqual(conversation, self.roster("large"))

    def test_roster_samples_at_most_one_thousand_recent_stored_rows(self):
        self.imports.import_path(self.meta_export("sampled", ["OldOnly"] + ["Recent"] * 1000))
        conversation = self.roster("sampled")
        self.assertEqual(conversation["sample_limit"], 1000)
        self.assertTrue(conversation["sample_truncated"])
        self.assertTrue(conversation["has_more"])
        self.assertEqual(self.senders(conversation), {"Recent": False})

    def test_large_sender_roster_does_not_crowd_matching_evidence_out_of_prompt(self):
        self.imports.import_path(
            self.meta_export("budget", [f"Sender {index:03}" for index in range(51)])
        )
        matching_record = self.records("budget")[25]
        prompt, sources = self.agent._context(
            "AttributionFixture budget statement 25", self.settings.chat_model
        )
        self.assertTrue(any(item.get("record_id") == matching_record["id"] for item in sources))
        self.assertIn("AttributionFixture budget statement 25.", prompt)

    def test_unknown_dates_do_not_erase_known_conversation_senders(self):
        with self.db.connect() as c:
            c.execute("UPDATE import_records SET occurred_at=NULL WHERE thread_id='first'")
        self.assertEqual(
            self.senders(self.roster()),
            {"Robin": False, "summercloud": False, "Avery": False},
        )
        result = self.retriever.search("AttributionFixture", semantic=False)
        self.assertTrue(all(item["context"] == [] for item in result))
        self.assertTrue(all(item["conversation"]["thread_id"] == "first" for item in result))

    def test_missing_thread_is_not_a_conversation(self):
        self.assertIsNone(self.roster(""))
        self.assertIsNone(self.roster("does-not-exist"))

    def test_assistant_system_and_tool_roles_never_become_the_user(self):
        mapping = {}
        for index, (role, author) in enumerate(
            [
                ("user", "Robin"),
                ("assistant", "Robin"),
                ("system", "Robin"),
                ("tool", "Robin"),
                ("assistant", "Avery"),
            ]
        ):
            mapping[str(index)] = {
                "parent": str(index - 1) if index else None,
                "message": {
                    "id": str(index),
                    "author": {"role": role, "name": author},
                    "create_time": 1700000000 + index,
                    "content": {"parts": [f"AttributedChatGPTFixture {role} {index}."]},
                },
            }
        path = self.root / "conversations.json"
        path.write_text(
            json.dumps([{"id": "roles", "title": "Roles", "mapping": mapping, "current_node": "4"}])
        )
        self.imports.import_path(path)
        for row in self.records("roles", "chatgpt"):
            self.assertIs(
                self.imports.store.record(row["id"])["author_is_self"], row["role"] == "user"
            )
        self.imports.store.identify("chatgpt", "Robin")
        self.imports.store.identify("chatgpt", "Avery")
        for row in self.records("roles", "chatgpt"):
            self.assertIs(
                self.imports.store.record(row["id"])["author_is_self"], row["role"] == "user"
            )
        self.assertFalse(self.senders(self.roster("roles", "chatgpt"))["Avery"])
        eligible = list(self.imports.store._proposal_records("chatgpt", "Robin", None))
        self.assertEqual({row["role"] for row in eligible}, {"user"})
        discovered = MemoryDiscovery(self.db, self.provider, self.settings).rows(
            {
                "scope": {"query": "AttributedChatGPTFixture", "filters": {"platform": "chatgpt"}},
                "options": {"limit": 10, "batch": 10},
                "progress": {},
            },
            Event(),
        )
        user_ids = {row["id"] for row in self.records("roles", "chatgpt") if row["role"] == "user"}
        self.assertEqual({row["id"] for row in discovered}, user_ids)

    def test_new_identity_annotation_does_not_rewrite_saved_turn_sources(self):
        cid = self.agent.new_conversation("Before confirmation")
        self.agent.ask("AttributionFixture", cid, lambda *_: False)
        previous = self.db.transcript(cid)["turns"][0]["sources"]
        robin_sources = [item for item in previous if item.get("author") == "Robin"]
        self.assertTrue(robin_sources)
        self.assertTrue(all(item["author_is_self"] is False for item in robin_sources))
        self.imports.store.identify("instagram", "Robin")
        current = self.retriever.search("AttributionFixture", semantic=False)
        self.assertTrue(
            all(item["author_is_self"] is True for item in current if item["author"] == "Robin")
        )
        self.assertEqual(self.db.transcript(cid)["turns"][0]["sources"], previous)

    def test_retrieval_and_model_context_include_speaker_identity_and_thread_scope(self):
        self.imports.store.identify("instagram", "Robin")
        results = self.retriever.search("AttributionFixture", semantic=False)
        self.assertEqual({item["author"] for item in results}, {"Robin", "summercloud", "Avery"})
        for item in results:
            self.assertIs(item["author_is_self"], item["author"] == "Robin")
            self.assertEqual(item["conversation"]["thread_id"], "first")
            for neighbor in item["context"]:
                self.assertIs(neighbor["author_is_self"], neighbor["author"] == "Robin")
                self.assertEqual(neighbor["thread_id"], "first")
        with patch.object(self.retriever, "search", return_value=[results[0]]):
            prompt, sources = self.agent._context("AttributionFixture", self.settings.chat_model)
        primary = next(line for line in prompt.splitlines() if line.startswith('{"title":'))
        attribution = json.loads(primary)
        self.assertEqual(attribution["author_is_self"], results[0]["author_is_self"])
        self.assertEqual(attribution["thread_id"], "first")
        self.assertEqual(attribution["conversation"], results[0]["conversation"])
        self.assertTrue(any(source.get("conversation") for source in sources))
        neighbor_blocks = [
            json.loads(line) for line in prompt.splitlines() if line.startswith('{"source_id": "R')
        ]
        self.assertTrue(neighbor_blocks)
        self.assertTrue(
            all(
                item["thread_id"] == "first" and "author_is_self" in item
                for item in neighbor_blocks
            )
        )
