"""Overview, continuity and evidence transparency use disposable data."""

import json
import threading
from types import SimpleNamespace
from unittest.mock import patch

import test_release

from jarvis.background import BackgroundJobs
from jarvis.dashboard import inbox_snapshot, project_brief, snapshot
from jarvis.import_service import ImportService, InboxWatcher
from jarvis.profile import ProfileService, token
from jarvis.projects import ProjectService
from jarvis.web import LocalServer, WebApp


class DashboardTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.imports = ImportService(self.settings, self.db)
        self.app = SimpleNamespace(
            agent=self.agent,
            imports=self.imports,
            watcher=InboxWatcher(self.imports),
            background=BackgroundJobs(self.agent),
        )

    def test_inbox_receipts_partial_upload_changes_and_bounds(self):
        path = self.settings.inbox / "notes.txt"
        path.write_text("Cedar project evidence")
        self.imports.import_path(path)
        pending = self.settings.inbox / "new.txt"
        pending.write_text("Waiting for import")
        (self.settings.inbox / "upload.txt.part").write_text("Partial")
        (self.settings.inbox / "link").symlink_to(path)
        result = inbox_snapshot(self.app)
        self.assertEqual(result["counts"]["complete"], 1)
        self.assertEqual(result["counts"]["waiting"], 1)
        self.assertEqual(result["counts"]["uploading"], 1)
        self.assertEqual(result["scanned"], 3)
        path.write_text("Changed content needs importing")
        self.assertEqual(inbox_snapshot(self.app)["counts"]["waiting"], 2)
        self.assertTrue(inbox_snapshot(self.app, limit=1)["truncated"])

    def test_memory_conflict_counts_and_project_brief_are_read_only(self):
        path = self.root / "cedar.txt"
        path.write_text("Cedar project uses SQLite. Next step: test recovery.")
        batch = self.imports.import_path(path)
        record = self.imports.store.records(import_id=batch["id"])["records"][0]["id"]
        ProfileService(self.db).update("project", "Cedar", token(None))
        self.imports.store.propose("project", "Other", record, "Cedar")
        service = ProjectService(self.db)
        project = service.create("Cedar")
        service.pin(project, record)
        service.item(project, "next_step", "Test recovery", record, "test recovery")
        before = len(self.db.conversations())
        brief = project_brief(self.app, project)
        self.assertEqual(brief["items"][0]["note"], "Test recovery")
        self.assertEqual(brief["evidence"][0]["id"], record)
        self.assertEqual(len(self.db.conversations()), before)
        data = snapshot(self.app)
        self.assertEqual(data["memory"]["approved"], 1)
        self.assertEqual(data["memory"]["pending"], 1)
        self.assertEqual(data["memory"]["conflicts"], 1)
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',json('true')) WHERE id=?",
                (record,),
            )
        brief = project_brief(self.app, project)
        self.assertEqual(brief["needs_review"], 1)
        self.assertEqual(brief["items"], [])
        self.assertEqual(brief["evidence"], [])

    def test_personal_memory_snapshot_survives_later_edits(self):
        ProfileService(self.db).update("preferred_editor", "Vim", token(None))
        cid = self.agent.new_conversation()
        self.agent.ask("What editor do I prefer?", cid, lambda *_: False)
        before = self.db.transcript(cid)["turns"][0]["sources"]
        memory = next(
            source for source in before if source.get("context_kind") == "personal_memory"
        )
        self.assertEqual(memory["text"], "Vim")
        self.assertTrue(memory["source_id"].startswith("M"))
        fact = ProfileService(self.db).snapshot()["facts"][0]
        ProfileService(self.db).update("preferred_editor", "VS Code", fact["review_token"])
        self.assertEqual(self.db.transcript(cid)["turns"][0]["sources"], before)

    def test_natural_question_prefers_named_record_over_attachment_inventory(self):
        path = self.root / "repos.json"
        path.write_text(
            json.dumps(
                [
                    {
                        "type": "repository",
                        "url": "https://github.com/example/Cedar-Projects",
                        "owner": "https://github.com/example",
                        "name": "Cedar-Projects",
                        "description": "Internship projects and database practice",
                    }
                ]
            )
        )
        self.imports.import_path(path)
        for number in range(12):
            image = self.root / f"Cedar-Projects repository image {number}.png"
            image.write_bytes(b"inventory")
            self.imports.import_path(image)
        found = self.retriever.search(
            "What is my Cedar-Projects repository for?", 5, semantic=False
        )
        self.assertEqual(found[0]["title"], "Cedar-Projects")
        self.assertEqual(self.retriever.search("ZEBRAUNKNOWN95177289", semantic=False), [])
        self.assertEqual(self.retriever.search("what is my", semantic=False), [])

    def test_grouped_citation_labels(self):
        from jarvis.citations import labels

        self.assertEqual(
            labels("[K0123456789abcdef, M0000000000000000] and [P" + "a" * 32 + "]"),
            {"K0123456789abcdef", "M0000000000000000", "P" + "a" * 32},
        )
        self.assertEqual(labels("K0123456789abcdef outside brackets"), set())

    def test_unclosed_citation_runs_do_not_cross_lines(self):
        from jarvis.citations import labels

        incomplete = "[" * 12000 + "K0123456789abcdef"
        text = incomplete + "\n] [[M0000000000000000]] [] " + incomplete
        self.assertEqual(labels(text), {"M0000000000000000"})

    def test_snapshot_and_brief_never_run_models_imports_or_mutate_the_library(self):
        path = self.settings.inbox / "pending.txt"
        path.write_text("Cedar waiting for review")
        project = ProjectService(self.db).create("Cedar")
        self.app.background.enqueue("embed", {"query": "Cedar"})
        with self.db.connect() as c:
            before = list(c.iterdump())
        with (
            patch.object(self.provider, "embed", side_effect=AssertionError("unexpected model")),
            patch.object(
                self.provider, "chat_stream", side_effect=AssertionError("unexpected model")
            ),
            patch.object(
                self.imports, "import_path", side_effect=AssertionError("unexpected import")
            ),
        ):
            result = snapshot(self.app)
            brief = project_brief(self.app, project)
        self.assertEqual(result["inbox"]["counts"]["waiting"], 1)
        self.assertEqual(result["jobs"][0]["status"], "queued")
        self.assertEqual(brief["evidence"], [])
        self.assertEqual(brief["conversations"], [])
        with self.db.connect() as c:
            self.assertEqual(list(c.iterdump()), before)

    def test_memory_review_counts_distinguish_same_values_and_retired_sources(self):
        for name in ["one", "two"]:
            path = self.root / (name + ".txt")
            path.write_text("Cedar " + name)
            self.imports.import_path(path)
        records = self.imports.store.records()["records"]
        first, second = [row["id"] for row in records]
        self.imports.store.propose("approved", "Cedar", first, "Cedar")
        proposal = self.imports.store.proposals()[0]
        self.imports.store.review(proposal["id"], "approve", proposal["review_token"])
        self.imports.store.propose("same", "Cedar", first, "Cedar")
        self.imports.store.propose("same", "Cedar", second, "Cedar")
        self.imports.store.propose("alternatives", "First", first, "Cedar")
        self.imports.store.propose("alternatives", "Second", second, "Cedar")
        before = snapshot(self.app)["memory"]
        self.assertEqual(
            before, {"approved": 1, "pending": 4, "conflicts": 1, "sources_needing_review": 0}
        )
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',json('true')) WHERE id=?",
                (first,),
            )
        after = snapshot(self.app)["memory"]
        self.assertEqual(after["approved"], 1)
        self.assertEqual(after["sources_needing_review"], 1)
        self.assertEqual(self.db.list_memories(current_only=True), [])
        self.assertFalse(ProfileService(self.db).snapshot()["facts"][0]["evidence_current"])

    def test_inbox_hidden_links_failures_partial_receipts_and_display_bound(self):
        hidden = self.settings.inbox / ".hidden"
        hidden.mkdir()
        (hidden / "private.txt").write_text("Hidden")
        (self.settings.inbox / ".hidden.txt").write_text("Hidden")
        external = self.root / "outside"
        external.mkdir()
        (external / "outside.txt").write_text("Outside")
        (self.settings.inbox / "linked-folder").symlink_to(external, target_is_directory=True)
        for index in range(24):
            (self.settings.inbox / f"pending-{index}.txt").write_text("Waiting")
        path = self.settings.inbox / "partial.txt"
        path.write_text("Cedar partial import")
        imported = self.imports.import_path(path)
        with self.db.connect() as c:
            c.execute("UPDATE imports SET status='partial' WHERE id=?", (imported["id"],))
        error = self.settings.inbox / "unreadable.txt"
        error.write_text("Cedar")
        original = self.imports.signature

        def signature(path):
            if path == error:
                raise OSError("file changed during inspection")
            return original(path)

        with patch.object(self.imports, "signature", side_effect=signature):
            result = inbox_snapshot(self.app)
        self.assertEqual(result["scanned"], 26)
        self.assertEqual(result["counts"]["waiting"], 24)
        self.assertEqual(result["counts"]["partial"], 1)
        self.assertEqual(result["counts"]["error"], 1)
        self.assertEqual(len(result["files"]), 20)
        self.assertFalse(result["truncated"])


class DashboardWebTests(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        super().setUp()
        self.app = WebApp(self.agent, "synthetic-dashboard-token-" * 2)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        super().tearDown()

    def test_overview_and_brief_guards_and_malformed_project_ids(self):
        project = ProjectService(self.db).create("Synthetic Cedar")
        for path in ["/api/dashboard", "/api/project-brief?id=" + project]:
            for headers in [
                {"Authorization": ""},
                {"Host": "attacker.example"},
                {"Origin": "https://attacker.example"},
                {"Origin": "null"},
                {"Sec-Fetch-Site": "cross-site"},
            ]:
                with self.subTest(path=path, headers=headers):
                    self.assertEqual(self.request(path, headers=headers)[0], 403)
            self.assertEqual(self.request(path)[0], 200)
        for suffix in ["", "?id=invalid", "?id=" + "a" * 32]:
            with self.subTest(suffix=suffix):
                self.assertEqual(self.request("/api/project-brief" + suffix)[0], 400)
        self.assertEqual(self.db.conversations(), [])
        self.assertEqual(self.provider.received, [])

    def test_search_rejects_falsey_non_object_filters_at_http_boundary(self):
        for filters in [[], "", False, 0]:
            with self.subTest(filters=filters):
                self.assertEqual(
                    self.request("/api/continuity/search", {"query": "Cedar", "filters": filters})[
                        0
                    ],
                    400,
                )
