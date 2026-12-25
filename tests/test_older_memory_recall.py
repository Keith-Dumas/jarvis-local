"""Retrieve older approved facts in disposable stores without opening personal archives."""

import json
from unittest.mock import patch

import test_release
from test_imports import export_message

from jarvis import memory_recall as recall
from jarvis.import_service import ImportService


class OlderMemoryTests(test_release.Fixture):
    def add_newer(self, count=150):
        with self.db.connect() as c:
            c.execute("UPDATE memories SET updated_at='2000-01-01'")
            c.executemany(
                """INSERT INTO memories(key,value,source,created_at,updated_at)
                   VALUES(?,?,'web_user','2020-01-01','2020-01-01')""",
                ((f"unrelated.{n}", "Latest project release date") for n in range(count)),
            )

    def keys(self, query):
        return [row["key"] for row in recall.context_memories(self.db, query)]

    def test_distinctive_subject_beats_common_words_and_reaches_a_cited_prompt(self):
        self.db.upsert_memory("project.moonstone", "Trial begins next Tuesday")
        self.add_newer()
        query = "What is the latest project release date for Moonstone?"
        system, sources = self.agent._context(query, self.settings.chat_model, retrieve=False)
        facts = [s for s in sources if s.get("context_kind") == "personal_memory"]
        self.assertEqual(facts[0]["title"], "project.moonstone")
        self.assertIn("Trial begins next Tuesday", system)
        self.assertIn(f"[{facts[0]['source_id']}]", system)
        self.assertLessEqual(len(facts), 20)
        self.assertLessEqual(
            sum(len(s) + 1 for s in system.splitlines() if s.startswith("[M")), 3000
        )
        self.assertFalse(self.provider.embedding_calls)

    def test_subject_in_value_is_exact_casefolded_and_generic_questions_stay_recent(self):
        self.db.upsert_memory("longterm.local", "Personal project Mélange uses Juniper")
        self.add_newer()
        self.assertEqual(self.keys("Where do we use MÉLANGE?")[0], "longterm.local")
        self.assertNotIn("longterm.local", self.keys("What is Juniperberry?"))
        with patch.object(recall, "_older_window", side_effect=AssertionError):
            self.assertNotIn(
                "longterm.local", self.keys("Tell me about my saved personal project facts.")
            )
            self.assertNotIn("longterm.local", self.keys("What do you remember about me?"))

    def test_fresh_edits_and_deletions_and_topic_priority(self):
        self.db.upsert_memory("preferences.editor", "Blue Editor")
        self.db.upsert_memory("bridge.workflow", "Aurora")
        self.add_newer()
        self.assertEqual(self.keys("Which editor do I prefer for Aurora?")[0], "preferences.editor")
        self.assertEqual(self.keys("Explain Aurora")[0], "bridge.workflow")
        self.db.upsert_memory("bridge.workflow", "Lakeside")
        with self.db.connect() as c:
            c.execute("UPDATE memories SET updated_at='1999' WHERE key='bridge.workflow'")
        self.assertNotIn("bridge.workflow", self.keys("Explain Aurora"))
        self.assertEqual(self.keys("Explain Lakeside")[0], "bridge.workflow")
        self.db.delete_memory("bridge.workflow")
        self.assertNotIn("bridge.workflow", self.keys("Explain Lakeside"))

    def test_unreviewed_or_withdrawn_import_never_becomes_a_subject_hit(self):
        service = ImportService(self.settings, self.db)
        path = self.root / "conversations.json"
        path.write_text(json.dumps([export_message()]))
        service.import_path(path)
        proposal = service.store.proposals()[0]
        service.store.edit(proposal["id"], proposal["key"], "Moonstone", proposal["review_token"])
        proposal = service.store.proposals()[0]
        self.assertNotIn(proposal["key"], self.keys("Recall Moonstone"))
        service.store.review(proposal["id"], "approve", proposal["review_token"])
        self.add_newer()
        self.assertEqual(self.keys("Recall Moonstone")[0], proposal["key"])
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',1) WHERE id=?",
                (proposal["record_id"],),
            )
        self.assertNotIn(proposal["key"], self.keys("Recall Moonstone"))
        self.assertNotIn(proposal["key"], self.keys(proposal["key"]))

    def test_global_recency_and_exact_key_probes_extend_beyond_the_additional_sample(self):
        self.add_newer(4000)
        with self.db.connect() as c:
            c.execute("UPDATE memories SET key='project.iris.launch' WHERE id=2000")
            c.execute("UPDATE memories SET value='Kestrel' WHERE id=1")
            extra = list(recall._older_window(c))
        self.assertEqual(len(extra), recall._HEAD + recall._TAIL)
        self.assertFalse(any(row["id"] == 2000 for row in extra))
        self.assertEqual(self.keys("When is PROJECT.IRIS.LAUNCH?")[0], "project.iris.launch")
        self.assertEqual(self.keys("Recall Kestrel")[0], "unrelated.0")
        self.db.upsert_memory("project.iris.launch", "Midnight")
        self.assertEqual(self.keys("What do you remember?")[0], "project.iris.launch")

    def test_compound_terms_are_bounded_and_small_stores_skip_extra_pass(self):
        self.db.upsert_memory("project.example", "Selected")
        with patch.object(recall, "_older_window", side_effect=AssertionError):
            self.assertEqual(self.keys("Example?"), ["project.example"])
        for text in (
            ".".join("T" + str(i) for i in range(900)),
            " ".join("Topic_" + str(i) for i in range(700)),
        ):
            terms, keys = recall._subjects(text)
            self.assertLessEqual(len(terms), 20)
            self.assertLessEqual(len(keys), 41)
            self.assertTrue(all(len(key) <= 120 for key in keys))
