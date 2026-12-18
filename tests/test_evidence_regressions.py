"""New retrieval must respect evidence lifecycle without rewriting saved turns."""

import json
from unittest.mock import patch

import test_release

from jarvis.import_service import ImportService
from jarvis.knowledge import filters_sql, neighbors
from jarvis.ollama import OllamaError
from jarvis.projects import ProjectService
from jarvis.semantic import store_embeddings


class EvidenceRegressionTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.imports = ImportService(self.settings, self.db)
        path = self.root / "messages.json"
        path.write_text(
            json.dumps(
                {
                    "title": "Cedar decisions",
                    "thread_path": "cedar-thread",
                    "participants": [{"name": "Robin"}],
                    "messages": [
                        {
                            "sender_name": "Robin",
                            "timestamp_ms": 1700000000000 + index * 1000,
                            "content": f"Cedar {text}",
                        }
                        for index, text in enumerate(
                            ["before", "WITHDRAWN8421", "ANCHOR7391", "INACTIVE9235", "after"]
                        )
                    ],
                }
            )
        )
        self.imports.import_path(path)
        with self.db.connect() as c:
            self.records = [
                dict(row) for row in c.execute("SELECT * FROM import_records ORDER BY occurred_at")
            ]

    def retire_neighbors(self):
        with self.db.connect() as c:
            for index, key, value in [(1, "withdrawn", True), (3, "active_branch", False)]:
                c.execute(
                    "UPDATE import_records SET metadata=json_set(metadata,?,json(?)) WHERE id=?",
                    ("$." + key, json.dumps(value), self.records[index]["id"]),
                )

    def test_retired_neighbors_stay_out_of_new_context_and_saved_turn_is_unchanged(self):
        cid = self.agent.new_conversation()
        self.agent.ask("ANCHOR7391", cid, lambda *_: False)
        previous = self.db.transcript(cid)["turns"][0]["sources"]
        self.assertTrue(any("WITHDRAWN8421" in source["text"] for source in previous))
        self.retire_neighbors()
        context = neighbors(self.db, self.records[2]["id"])
        self.assertEqual([row["id"] for row in context], [self.records[i]["id"] for i in (0, 4)])
        result = self.retriever.search("ANCHOR7391", semantic=False)
        self.assertEqual(result[0]["context"], context)
        current = self.agent.new_conversation()
        self.agent.ask("ANCHOR7391", current, lambda *_: False)
        supplied = json.dumps(self.provider.received[-1])
        self.assertNotIn("WITHDRAWN8421", supplied)
        self.assertNotIn("INACTIVE9235", supplied)
        self.assertEqual(self.db.transcript(cid)["turns"][0]["sources"], previous)
        self.assertIn("WITHDRAWN8421", self.imports.store.record(self.records[1]["id"])["content"])

    def test_source_dates_reach_the_model_and_remain_historical_in_all_snapshots(self):
        cid = self.agent.new_conversation()
        self.agent.ask("ANCHOR7391", cid, lambda *_: False)
        initial = self.db.transcript(cid)["turns"][0]["sources"]
        dates = {record["id"]: record["occurred_at"] for record in self.records}
        self.assertTrue(any(source["source_id"].startswith("R") for source in initial))
        for source in initial:
            self.assertEqual(source["occurred_at"], dates[source["record_id"]])
        system = self.provider.received[-1][0]["content"]
        self.assertIn('"occurred_at": "' + dates[self.records[2]["id"]] + '"', system)

        revised_date = "2026-01-01T00:00:00+00:00"
        with self.db.connect() as connection:
            connection.execute(
                "UPDATE import_records SET occurred_at=? WHERE id=?",
                (revised_date, self.records[2]["id"]),
            )
        newer = self.agent.new_conversation()
        self.agent.ask("ANCHOR7391", newer, lambda *_: False)
        current = self.db.transcript(newer)["turns"][0]["sources"]
        self.assertTrue(
            all(
                source["occurred_at"] == revised_date
                for source in current
                if source["record_id"] == self.records[2]["id"]
            )
        )
        self.assertEqual(self.db.transcript(cid)["turns"][0]["sources"], initial)

    def test_neighbors_preserve_same_timestamp_order_and_project_scope(self):
        tied = sorted(row["id"] for row in self.records[1:4])
        with self.db.connect() as c:
            c.executemany(
                "UPDATE import_records SET occurred_at=? WHERE id=?",
                [(self.records[2]["occurred_at"], record_id) for record_id in tied],
            )
        nearby = neighbors(self.db, tied[1], radius=1)
        self.assertEqual([row["id"] for row in nearby], [tied[0], tied[2]])
        projects = ProjectService(self.db)
        project = projects.create("Cedar")
        projects.pin(project, tied[2])
        nearby = neighbors(self.db, tied[1], radius=1, project_id=project)
        self.assertEqual([row["id"] for row in nearby], [tied[2]])

    def test_semantic_and_lexical_retrieval_exclude_retired_evidence(self):
        with self.db.connect() as c:
            chunks = [dict(row) for row in c.execute("SELECT id,text FROM chunks")]
        store_embeddings(self.db, "test-embed", chunks, [[1.0, 0.0]] * len(chunks))
        self.retire_neighbors()
        expected = {self.records[index]["id"] for index in (0, 2, 4)}
        for query, semantic in [("Cedar", False), ("unrelated terminology", True)]:
            with self.subTest(semantic=semantic):
                results = self.retriever.search(query, 10, semantic=semantic)
                self.assertEqual({row["record_id"] for row in results}, expected)
                for result in results:
                    self.assertTrue({row["id"] for row in result["context"]} <= expected)

    def test_scoped_semantic_search_handles_legacy_and_compact_vectors(self):
        with self.db.connect() as c:
            chunks = [
                dict(row)
                for row in c.execute(
                    "SELECT c.id,c.text,r.id AS record_id,r.platform FROM chunks c "
                    "JOIN import_records r ON r.document_id=c.document_id ORDER BY c.id LIMIT 3"
                )
            ]
            c.execute(
                "UPDATE chunks SET embedding='[1.0,0.0]', embedding_model='test-embed' "
                "WHERE id IN (?,?,?)",
                [row["id"] for row in chunks],
            )
        store_embeddings(self.db, "test-embed", chunks[1:], [[1.0, 0.0], [0.0, 1.0]])
        author_scope = {"author": "Robin", "platform": chunks[0]["platform"]}
        results = self.retriever.search("unrelated terminology", filters=author_scope)
        self.assertEqual(
            {row["record_id"] for row in results}, {row["record_id"] for row in chunks[:2]}
        )
        projects = ProjectService(self.db)
        project = projects.create("Cedar")
        projects.pin(project, chunks[0]["record_id"])
        results = self.retriever.search("unrelated terminology", filters={"project_id": project})
        self.assertEqual([row["record_id"] for row in results], [chunks[0]["record_id"]])
        self.assertEqual(results[0]["match"], "hybrid")
        with patch.object(self.provider, "embed", side_effect=AssertionError("empty vector scope")):
            self.assertEqual(
                self.retriever.search(
                    "unrelated terminology", filters={**author_scope, "author": "Absent"}
                ),
                [],
            )

    def test_project_fallback_is_labelled_scoped_and_has_no_foreign_context(self):
        projects = ProjectService(self.db)
        project = projects.create("Cedar")
        projects.pin(project, self.records[2]["id"])
        results = self.retriever.search(
            "ABSENT87532", filters={"project_id": project}, semantic=False
        )
        self.assertEqual([row["record_id"] for row in results], [self.records[2]["id"]])
        self.assertEqual(results[0]["match"], "project_context")
        self.assertEqual(results[0]["context"], [])
        empty = projects.create("Empty")
        self.assertEqual(
            self.retriever.search("Cedar", filters={"project_id": empty}, semantic=False), []
        )

    def test_embedding_failure_preserves_lexical_results_and_stable_source_ids(self):
        with self.db.connect() as c:
            chunks = [dict(row) for row in c.execute("SELECT id,text FROM chunks")]
        store_embeddings(self.db, "test-embed", chunks, [[1.0, 0.0]] * len(chunks))
        baseline = self.retriever.search("ANCHOR7391", semantic=False)
        with patch.object(self.provider, "embed", side_effect=OllamaError("offline")):
            self.assertEqual(self.retriever.search("ANCHOR7391"), baseline)
        without_context = self.retriever.search("ANCHOR7391", semantic=False, include_context=False)
        self.assertEqual(without_context[0]["source_id"], baseline[0]["source_id"])
        self.assertNotIn("context", without_context[0])

    def test_invalid_falsey_filters_and_query_limits_are_rejected(self):
        for invalid in [[], "", False, 0, ["platform"], {"platform": False}]:
            with self.subTest(filters=invalid), self.assertRaises(ValueError):
                filters_sql(invalid)
        for query, limit in [
            (None, 5),
            ("Cedar", True),
            ("Cedar", 0),
            ("Cedar", 51),
            ("x" * 4001, 5),
        ]:
            with self.subTest(query=query, limit=limit), self.assertRaises(ValueError):
                self.retriever.search(query, limit, semantic=False)
        self.assertEqual(self.retriever.search("' OR * : NOT \"", semantic=False), [])
