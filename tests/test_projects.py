import json
import re
import sqlite3
import threading
from contextlib import closing
from unittest.mock import patch

import test_release

from jarvis.background import BackgroundJobs
from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.projects import ProjectService
from jarvis.summaries import SummaryService
from jarvis.web import WebApp


class ProjectTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.projects = ProjectService(self.db)
        self.service = ImportService(self.settings, self.db)
        for filename, content in [
            ("cedar.txt", "Cedar project uses SQLite. Next step: test backup recovery."),
            ("private.txt", "Unrelated confidential plan about migrating Cedar to Mars."),
        ]:
            path = self.root / filename
            path.write_text(content)
            self.service.import_path(path)
        with self.db.connect() as c:
            self.record = c.execute(
                "SELECT id FROM import_records WHERE title='cedar.txt'"
            ).fetchone()[0]
            self.outside = c.execute(
                "SELECT id FROM import_records WHERE title='private.txt'"
            ).fetchone()[0]
        self.project = self.projects.create("Cedar", "Local notes project")

    def test_pin_search_neighbors_and_empty_project_do_not_leak(self):
        self.assertEqual(self.retriever.search("Cedar", filters={"project_id": self.project}), [])
        self.projects.pin(self.project, self.record)
        self.projects.pin(self.project, self.record)
        found = self.retriever.search("Cedar", filters={"project_id": self.project}, semantic=False)
        self.assertEqual([r["record_id"] for r in found], [self.record])
        fallback = self.retriever.search(
            "where did I leave off", filters={"project_id": self.project}, semantic=False
        )
        self.assertEqual(fallback[0]["record_id"], self.record)
        self.assertEqual(len(self.projects.timeline(self.project)["records"]), 1)
        self.projects.pin(self.project, self.record, remove=True)
        self.assertEqual(self.projects.timeline(self.project)["records"], [])
        self.assertEqual(self.service.store.record(self.record)["title"], "cedar.txt")

    def test_thread_group_includes_new_imports_without_crossing_threads(self):
        def write(messages):
            path = self.root / "instagram_messages.json"
            path.write_text(
                json.dumps(
                    {
                        "title": "Cedar discussion",
                        "thread_path": "cedar-thread",
                        "participants": [{"name": "Robin"}],
                        "messages": [
                            {
                                "sender_name": "Robin",
                                "timestamp_ms": 1700000000000 + i * 1000,
                                "content": text,
                            }
                            for i, text in enumerate(messages)
                        ],
                    }
                )
            )
            self.service.import_path(path)

        write(["Cedar first", "Cedar second"])
        with self.db.connect() as c:
            first = c.execute(
                "SELECT id FROM import_records WHERE content='Cedar first'"
            ).fetchone()[0]
        self.projects.pin(self.project, first)
        isolated = self.retriever.search(
            "Cedar first", filters={"project_id": self.project}, semantic=False
        )
        self.assertEqual(isolated[0]["context"], [])
        self.projects.link(self.project, "thread", "cedar-thread", "instagram")
        write(["Cedar first", "Cedar second", "Cedar later decision"])
        self.assertEqual(len(self.projects.timeline(self.project)["records"]), 3)
        found = self.retriever.search("Cedar", filters={"project_id": self.project}, semantic=False)
        self.assertTrue(any(row["context"] for row in found))
        link = self.projects.get(self.project)["links"][0]
        self.projects.unlink(self.project, link["id"])
        self.assertEqual(len(self.projects.timeline(self.project)["records"]), 1)

    def test_repository_and_import_links_deduplicate(self):
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET platform='github',metadata=? WHERE id=?",
                (json.dumps({"repository": "Robin/cedar"}), self.record),
            )
            import_id = c.execute(
                "SELECT import_id FROM record_origins WHERE record_id=?", (self.record,)
            ).fetchone()[0]
        self.projects.link(self.project, "repository", "Robin/cedar", "github")
        self.projects.link(self.project, "import", import_id)
        self.projects.link(self.project, "repository", "Robin/cedar", "github")
        self.assertEqual(len(self.projects.get(self.project)["links"]), 2)
        self.assertEqual(len(self.projects.timeline(self.project)["records"]), 1)
        self.assertEqual(
            len(self.retriever.search("", filters={"project_id": self.project}, semantic=False)), 1
        )

    def test_items_require_exact_evidence_and_record_revision_history(self):
        with self.assertRaisesRegex(ValueError, "Add this record"):
            self.projects.item(self.project, "decision", "Use SQLite", self.record, "uses SQLite")
        self.projects.pin(self.project, self.record)
        with self.assertRaisesRegex(ValueError, "exact"):
            self.projects.item(
                self.project, "decision", "Use SQLite", self.record, "fabricated quote"
            )
        item_id = self.projects.item(
            self.project, "decision", "Use SQLite", self.record, "uses SQLite"
        )
        item = self.projects.get(self.project)["items"][0]
        self.projects.item(
            self.project,
            "decision",
            "Use SQLite for local notes",
            self.record,
            "uses SQLite",
            item_id,
            item["revision"],
        )
        with self.assertRaisesRegex(ValueError, "changed"):
            self.projects.item(
                self.project, "decision", "stale", item_id=item_id, revision=item["revision"]
            )
        self.projects.pin(self.project, self.record, remove=True)
        self.assertEqual(len(self.projects.timeline(self.project)["records"]), 1)
        latest = self.projects.get(self.project)["items"][0]
        self.projects.item(
            self.project,
            "decision",
            latest["note"],
            self.record,
            latest["quote"],
            item_id,
            latest["revision"],
            "archived",
        )
        self.assertEqual(self.projects.timeline(self.project)["records"], [])
        self.assertEqual(self.db.list_memories(), [])
        self.assertTrue(
            any(
                json.loads(e["detail"]).get("before")
                for e in self.projects.get(self.project)["events"]
            )
        )

    def test_archive_restore_and_stale_project_edit(self):
        project = self.projects.get(self.project)
        self.projects.update(self.project, project["revision"], "Cedar", "Kept", "archived")
        with self.assertRaisesRegex(ValueError, "archived"):
            self.projects.pin(self.project, self.record)
        with self.assertRaisesRegex(ValueError, "archived"):
            self.projects.new_conversation(self.project, "No")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.projects.update(self.project, project["revision"], "stale", "", "active")
        self.projects.update(self.project, project["revision"] + 1, "Cedar", "Kept", "active")
        self.projects.pin(self.project, self.record)
        self.assertEqual(len(self.projects.timeline(self.project)["records"]), 1)

    def test_chat_and_tool_keep_project_scope_on_resume(self):
        self.projects.pin(self.project, self.record)
        self.projects.item(self.project, "next_step", "Run Cedar recovery drill")
        self.db.upsert_memory("editor", "Vim", "user")
        conversation = self.projects.new_conversation(self.project, "Cedar chat")
        captured = []

        def provider(model, messages, tools=None, cancel=None):
            captured.append(messages.copy())
            if messages[-1]["role"] == "tool":
                yield {"message": {"content": "Evidence received."}, "done": True}
            else:
                yield {
                    "message": {
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "search_knowledge",
                                    "arguments": {"query": "Cedar"},
                                }
                            }
                        ]
                    },
                    "done": True,
                }

        with patch.object(self.provider, "chat_stream", side_effect=provider):
            self.agent.ask("Cedar progress?", conversation, lambda *_: False)
            self.agent.ask("Continue Cedar", conversation, lambda *_: False)
        for messages in captured:
            serialized = json.dumps(messages)
            self.assertNotIn("Unrelated confidential", serialized)
            self.assertIn("Vim", serialized)
            self.assertIn("Run Cedar recovery drill", serialized)
        self.assertEqual(self.projects.for_conversation(conversation)["id"], self.project)
        self.assertEqual(len(self.db.transcript(conversation)["turns"]), 2)
        for turn in self.db.transcript(conversation)["turns"]:
            self.assertTrue(all(s.get("record_id") != self.outside for s in turn["sources"]))

    def test_existing_conversation_cannot_be_rebound_by_web_request(self):
        general = self.agent.new_conversation("General")
        app = WebApp(self.agent, "t" * 40)
        with self.assertRaisesRegex(ValueError, "different scope"):
            app.start("hi", general, project_id=self.project)
        self.assertIsNone(self.projects.for_conversation(general))
        with self.assertRaisesRegex(ValueError, "Invalid project"):
            app.start("hi", None, project_id=0)

    def test_project_jobs_and_summaries_stay_scoped_and_expire_after_edits(self):
        self.projects.pin(self.project, self.record)
        item_id = self.projects.item(self.project, "next_step", "Test Cedar recovery")
        jobs = BackgroundJobs(self.agent)
        jobs.enqueue("embed", {"filters": {"project_id": self.project}}, {"limit": 1})
        jobs.step(jobs.list()[0])
        with self.db.connect() as c:
            ids = [
                r[0]
                for r in c.execute(
                    "SELECT r.id FROM semantic_vectors v JOIN chunks ch ON ch.id=v.chunk_id JOIN import_records r ON r.document_id=ch.document_id"
                )
            ]
        self.assertEqual(ids, [self.record])
        service = SummaryService(self.db, self.retriever, self.provider, self.settings)

        def cited(model, messages, tools=None, cancel=None):
            self.assertNotIn("Unrelated confidential", messages[-1]["content"])
            self.assertIn("Test Cedar recovery", messages[-1]["content"])
            label = re.search(r"K[0-9a-f]{16}", messages[-1]["content"])[0]
            yield {"message": {"content": f"Test Cedar recovery [{label}]."}, "done": True}

        with patch.object(self.provider, "chat_stream", side_effect=cited):
            summary_id = service.generate(
                {"filters": {"project_id": self.project}}, threading.Event()
            )
        service.review(summary_id, "saved")
        self.assertEqual(len(service.recall("Cedar", self.project)), 1)
        other = self.projects.create("Other")
        self.assertEqual(service.recall("Cedar", other), [])
        item = self.projects.get(self.project)["items"][0]
        self.projects.item(
            self.project,
            "next_step",
            "Already tested",
            item_id=item_id,
            revision=item["revision"],
            status="done",
        )
        self.assertEqual(service.recall("Cedar", self.project), [])
        self.assertEqual(len(service.list("saved", self.project)), 1)

    def test_schema_four_backup_preserves_v4_rows_and_restore_project_data(self):
        with self.db.connect() as c:
            c.execute("DROP VIEW effective_memory_proposals")
            c.execute("DROP TABLE memory_proposal_revisions")
            c.execute("DROP VIEW project_members")
            c.execute("DROP VIEW project_members_direct")
            c.execute("DROP TABLE ocr_events")
            c.execute("DROP TABLE ocr_pages")
            for name in (
                "conversation_projects",
                "project_events",
                "project_items",
                "project_records",
                "project_links",
                "projects",
            ):
                c.execute("DROP TABLE " + name)
            c.execute("PRAGMA user_version=4")
            before = [tuple(r) for r in c.execute("SELECT * FROM import_records ORDER BY id")]
        Database(self.db.path)
        Database(self.db.path)
        with self.db.connect() as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 7)
            self.assertEqual(
                before, [tuple(r) for r in c.execute("SELECT * FROM import_records ORDER BY id")]
            )
        backups = list((self.root / "backups").glob("schema-4-*.sqlite3"))
        self.assertEqual(len(backups), 1)
        with closing(sqlite3.connect(backups[0])) as c, c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 4)
        project = self.projects.create("Recovered project")
        self.projects.pin(project, self.record)
        self.projects.item(project, "next_step", "Keep this")
        snapshot = self.db.backup(self.root / "full.sqlite3")
        restored = Database.restore(snapshot, self.root / "restored")
        recovered = ProjectService(Database(restored))
        self.assertEqual(recovered.get(project)["items"][0]["note"], "Keep this")
        self.assertEqual(recovered.timeline(project)["records"][0]["id"], self.record)
