"""Exercise the real import index and search with synthetic cross-thread questions.

The separate model benchmarks supply preselected messages. Here, all ten sets
share one index. Count required evidence in retrieval before answer generation.
"""

import importlib
import sys
from pathlib import Path
from unittest.mock import patch

import test_release

from jarvis.import_service import ImportService
from jarvis.importers.formats import Record
from jarvis.inbox_lookup import lookup

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    CASES = {
        **importlib.import_module("quality_inbox_cases")._TASKS,
        **importlib.import_module("quality_inbox_holdout_cases")._TASKS,
    }


class IndexedInboxTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        service = ImportService(self.settings, self.db)
        batch = "a" * 64
        self.keys = {}
        records = []
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO imports VALUES (?,?,?,0,'complete','{}','now','now')",
                (batch, "synthetic.zip", "synthetic"),
            )
            c.execute(
                "INSERT INTO import_inputs VALUES (?,'test',?)",
                (str(self.settings.inbox / "synthetic.zip"), batch),
            )
        for name, (_, _, _, rows) in CASES.items():
            for index, row in enumerate(rows):
                entry = Record(
                    row["platform"],
                    "message",
                    f"{name}-{index}",
                    name + row["title"],
                    row["title"],
                    row["author"],
                    row["role"],
                    row["occurred_at"],
                    row["text"],
                    str(index),
                )
                self.keys[name, index] = entry.id
                records.append((entry, name + ".json"))
        service._commit(batch, records, len(records), [], [])

    def test_short_topic_and_full_question_retrieve_required_sources(self):
        # Only eight questions have a known supporting set. The two questions
        # with insufficient evidence contribute distractors but have no recall score.
        for name, (question, _, required, rows) in CASES.items():
            if not required:
                continue
            target = {self.keys[name, idx] for idx in required}
            with self.subTest(question=name, mode="title"):
                topic = rows[required[0]]["title"]
                page = lookup(self.db, self.settings.inbox, topic)
                self.assertFalse(target - {r["record_id"] for r in page})
            with self.subTest(question=name, mode="question"):
                hits = self.retriever.search(question, limit=5, semantic=False)
                visible = {r["record_id"] for r in hits}
                visible.update(n["id"] for r in hits for n in r.get("context", []))
                self.assertFalse(target - visible)
        self.assertFalse(self.provider.embedding_calls)

    def test_required_evidence_survives_prompt_budget(self):
        from dataclasses import replace

        from jarvis import qwen4

        for window, chars in ((8192, 18000), (65536, 130000)):
            self.agent.settings = replace(self.settings, context_tokens=window, context_chars=chars)
            for name, (question, _, required, _) in CASES.items():
                if not required:
                    continue
                with self.subTest(window=window, question=name):
                    target = {self.keys[name, idx] for idx in required}
                    blocks = []
                    self.agent._context(question, qwen4.ABLITERATED_MODEL, turn_evidence=blocks)
                    visible = {
                        r["record_id"]
                        for block, sources in blocks
                        for r in sources
                        if r.get("record_id") and r["source_id"] in block
                    }
                    self.assertFalse(target - visible)
