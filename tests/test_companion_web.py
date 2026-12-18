"""Exercise the companion's scoped credential and document origins locally."""

import json
import stat
import threading
from dataclasses import replace
from unittest.mock import patch

import test_release

from jarvis import model_controls, qwen4
from jarvis.companion_web import SEARCH, STATUS, TOKEN_NAME, inbox_key
from jarvis.ingestion import Ingester
from jarvis.web import LocalServer, WebApp


class CompanionBridgeTests(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        super().setUp()
        self.settings = self.agent.settings = replace(self.settings, import_watch=False)
        self.app = WebApp(self.agent, "fixture-bridge-" * 4)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        super().tearDown()

    def bridge(self, path, data=None, headers=None):
        return self.request(
            path, data, {"Authorization": "Bearer " + self.app.companion_token, **(headers or {})}
        )

    def search(self, query, **options):
        status, data, headers = self.bridge(SEARCH, {"query": query, **options})
        self.assertEqual(status, 200, data)
        self.assertEqual(headers["Cache-Control"], "no-store")
        return json.loads(data)["sources"]

    def test_scoped_key_does_not_have_full_api_access(self):
        key = self.settings.home / TOKEN_NAME
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        self.assertEqual(inbox_key(self.settings.home), self.app.companion_token)
        self.assertNotEqual(self.app.token, self.app.companion_token)
        with patch.object(qwen4, "installed_models", return_value=[]):
            self.assertEqual(
                json.loads(self.bridge(STATUS)[1]),
                {
                    "available": True,
                    "jarvis_model": None,
                    "qwen4_models": [],
                    "qwen4_budget": {"context_tokens": 8192, "response_tokens": 2048},
                },
            )
        self.assertEqual(self.request(STATUS)[0], 403)
        self.assertEqual(self.bridge("/api/status")[0], 403)
        self.assertEqual(self.bridge("/api/conversations")[0], 403)
        self.assertEqual(self.bridge("/api/import-download/" + "f" * 64)[0], 400)
        self.assertEqual(self.bridge(SEARCH)[0], 403)
        self.assertEqual(self.bridge(STATUS, headers={"Origin": "http://127.0.0.1:8767"})[0], 403)
        self.assertEqual(self.bridge(STATUS + "?key=ignored")[0], 400)
        key.chmod(0o644)
        self.assertIsNone(inbox_key(self.settings.home))

    def test_scoped_model_selection_tracks_auto_and_explicit_configuration(self):
        self.agent.settings = replace(self.agent.settings, auto_route=True)
        model_controls.save_token_budget(self.db, 131072, 8192, native=True)
        installed = [qwen4.ABLITERATED_MODEL]
        with patch.object(qwen4, "installed_models", return_value=installed):
            for policy, expected in [
                ("qwen4_abliterated", qwen4.ABLITERATED_MODEL),
                ("qwen4", qwen4.MODEL),
                ("fast", None),
            ]:
                model_controls.save_policy(self.db, policy)
                self.assertEqual(
                    json.loads(self.bridge(STATUS)[1]),
                    {
                        "available": True,
                        "jarvis_model": expected,
                        "qwen4_models": installed,
                        "qwen4_budget": {"context_tokens": 131072, "response_tokens": 8192},
                    },
                )
            self.agent.settings = replace(
                self.agent.settings, auto_route=False, chat_model=qwen4.MODEL
            )
            self.assertEqual(json.loads(self.bridge(STATUS)[1])["jarvis_model"], qwen4.MODEL)
        self.assertEqual(self.bridge("/api/model-settings")[0], 403)

    def test_only_inbox_receipt_origins_are_exposed(self):
        inside = self.settings.inbox / "note.txt"
        inside.write_text("WaypointFixture The cedar beacon is by the entrance.")
        self.app.imports.import_path(inside)

        sibling = self.settings.inbox.with_name("inbox-sibling")
        sibling.mkdir()
        outside = sibling / "note.txt"
        outside.write_text("WaypointFixture ClosetPrivateFixture")
        self.app.imports.import_path(outside)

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
        self.assertNotIn("path", hit)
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
        self.app.imports.import_path(source)
        self.app.imports.store.identify("instagram", "Self Speaker")
        hits = self.search("BeaconFixture", platform="instagram", owner_only=True)
        self.assertEqual(len(hits), 3)
        self.assertEqual(len({hit["record_id"] for hit in hits}), 3)
        for hit in hits:
            self.assertEqual(hit["author"], "Self Speaker")
            self.assertTrue(hit["author_is_self"])
            self.assertIn("BeaconFixture", hit["text"])
            self.assertLessEqual(len(hit["text"]), 600)
        self.assertEqual(self.search("BeaconFixture", platform="github"), [])
        with self.db.connect() as db:
            db.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',1) WHERE author='Self Speaker'"
            )
        self.assertEqual(self.search("BeaconFixture", platform="instagram", owner_only=True), [])

    def test_rejects_invalid_queries_scope_and_browse_arguments(self):
        for data in (
            {},
            {"query": ""},
            {"query": "x" * 501},
            {"query": 123},
            {"query": "\0"},
            {"query": "hello", "limit": 1000},
            {"query": "hello", "platform": "Instagram"},
            {"query": "hello", "platform": None},
            {"query": "hello", "owner_only": 1},
            {"query": "hello", "inbox": "/"},
        ):
            with self.subTest(data=data):
                self.assertEqual(self.bridge(SEARCH, data)[0], 400)
