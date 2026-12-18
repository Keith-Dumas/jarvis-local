"""Retired credentials must not authorize any JARVIS request."""

import json
import threading
from dataclasses import replace
from unittest.mock import patch

import test_release

from jarvis.import_service import ImportService
from jarvis.ingestion import Ingester
from jarvis.knowledge import lexical
from jarvis.web import LocalServer, WebApp


class RetiredRoutesTests(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        super().setUp()
        self.agent.settings = replace(self.settings, import_watch=False)
        self.legacy = self.settings.home / "companion-inbox-token"

    def start(self):
        self.app = WebApp(self.agent, "fixture-web-token-" * 3)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def test_fresh_install_does_not_issue_retired_credentials(self):
        self.start()
        self.assertFalse(self.legacy.exists())
        self.assertFalse(hasattr(self.app, "companion_token"))

    def test_existing_key_stays_untouched_and_cannot_read_inbox_or_run_agents(self):
        value = "r" * 43
        self.legacy.write_text(value + "\n")
        self.legacy.chmod(0o600)
        before = self.legacy.stat()
        self.start()
        self.assertEqual(self.legacy.read_text(), value + "\n")
        self.assertEqual(self.legacy.stat().st_ctime_ns, before.st_ctime_ns)
        retired = {
            "/api/companion/status": None,
            "/api/companion/search": {"query": "sample"},
            "/api/mira/open": {},
        }
        for path, body in retired.items():
            with self.subTest(path=path):
                self.assertEqual(self.request(path, body, {"Origin": self.server.origin})[0], 404)
                agent = {"Authorization": "Bearer " + self.app.agent_token}
                self.assertEqual(self.request(path, body, agent)[0], 403)
        for path, body in {
            **retired,
            "/api/status": None,
            "/api/memories": None,
            "/api/search?q=sample": None,
            "/api/agents": None,
            "/api/agents/run": {},
            "/api/model-load": {},
            "/api/phone/agent": None,
        }.items():
            with self.subTest(path=path):
                headers = {"Authorization": "Bearer " + value}
                self.assertEqual(self.request(path, body, headers)[0], 403)
        self.assertEqual(self.request("/api/memories")[0], 200)


class InboxScopeTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.imports = ImportService(self.settings, self.db)

    def search(self, query, **options):
        filters = {"platform": options["platform"]} if "platform" in options else None
        return self.retriever._sources(
            lexical(
                self.db,
                query,
                3,
                filters,
                inbox=self.settings.inbox,
                owner_only=options.get("owner_only", False),
            )
        )

    def test_only_inbox_receipt_origins_are_exposed(self):
        inside = self.settings.inbox / "note.txt"
        inside.write_text("WaypointFixture The cedar beacon is by the entrance.")
        self.imports.import_path(inside)

        sibling = self.settings.inbox.with_name("inbox-sibling")
        sibling.mkdir()
        outside = sibling / "note.txt"
        outside.write_text("WaypointFixture ClosetPrivateFixture")
        self.imports.import_path(outside)

        workspace = self.workspace / "private.txt"
        workspace.write_text("WaypointFixture WorkspacePrivateFixture")
        Ingester(self.db, self.provider, "test-embed").ingest(workspace)

        with patch.object(self.provider, "embed", side_effect=AssertionError("called embeddings")):
            result = self.search("WaypointFixture")
            self.assertEqual(len(result), 1)
            hit = result[0]
            self.assertEqual(hit["title"], "note.txt")
            self.assertIn("cedar beacon", hit["text"])
            self.assertEqual(hit["platform"], "documents")
            self.assertFalse(hit["author_is_self"])
            self.assertEqual(self.search("ClosetPrivateFixture"), [])
            self.assertEqual(self.search("WorkspacePrivateFixture"), [])
            self.assertEqual(self.search("what is my"), [])

        direct = self.retriever.search("cedar beacon", semantic=False, include_context=False)[0]
        self.assertEqual(hit["source_id"], direct["source_id"])
        self.assertEqual(hit["record_id"], direct["record_id"])
        self.assertNotIn("context", hit)

    def test_speaker_filters_and_result_limits(self):
        source = self.settings.inbox / "instagram-fixture.json"
        source.write_text(
            json.dumps(
                {
                    "thread_path": "synthetic",
                    "participants": [{"name": "Self Speaker"}, {"name": "Other Speaker"}],
                    "messages": [
                        {
                            "sender_name": "Other Speaker" if i == 0 else "Self Speaker",
                            "timestamp_ms": (i + 1) * 1000,
                            "content": "z" * 990 + f" BeaconFixture reply number {i}",
                        }
                        for i in range(6)
                    ],
                }
            )
        )
        self.imports.import_path(source)
        self.imports.store.identify("instagram", "Self Speaker")
        hits = self.search("BeaconFixture", platform="instagram", owner_only=True)
        self.assertEqual(len(hits), 3)
        self.assertEqual(len({hit["record_id"] for hit in hits}), 3)
        for hit in hits:
            self.assertEqual(hit["author"], "Self Speaker")
            self.assertTrue(hit["author_is_self"])
            self.assertIn("BeaconFixture", hit["text"])
        self.assertEqual(self.search("BeaconFixture", platform="github"), [])
        with self.db.connect() as db:
            db.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',1) WHERE author='Self Speaker'"
            )
        self.assertEqual(self.search("BeaconFixture", platform="instagram", owner_only=True), [])
