"""Profile and overview readers follow edited drafts while retaining original evidence."""

from types import SimpleNamespace

import test_release

from jarvis.background import BackgroundJobs
from jarvis.dashboard import snapshot
from jarvis.database import utc_now
from jarvis.import_service import ImportService, InboxWatcher
from jarvis.profile import ProfileService, token


class ProposalReaderTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.imports = ImportService(self.settings, self.db)
        self.profile = ProfileService(self.db)
        path = self.root / "evidence.txt"
        self.quote = "I prefer Neovim for writing code."
        path.write_text(self.quote)
        batch = self.imports.import_path(path)
        self.record_id = self.imports.store.records(import_id=batch["id"])["records"][0]["id"]
        self.app = SimpleNamespace(
            agent=self.agent,
            imports=self.imports,
            watcher=InboxWatcher(self.imports),
            background=BackgroundJobs(self.agent),
        )

    def proposal(self, key, value):
        self.imports.store.propose(key, value, self.record_id, self.quote)
        return next(
            proposal
            for proposal in self.imports.store.proposals()
            if proposal["key"] == key and proposal["value"] == value
        )

    def revision(self, proposal_id, key, value):
        # Seed a stored revision to test readers independently of the edit route.
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO memory_proposal_revisions(proposal_id,key,value,created_at) VALUES (?,?,?,?)",
                (proposal_id, key, value, utc_now()),
            )

    def test_revised_equal_value_clears_profile_and_overview_conflict_without_writes(self):
        self.profile.update("preferences.editor", "Neovim", token(None))
        proposal = self.proposal("preferences.editor", "Vim")
        self.assertEqual(snapshot(self.app)["memory"]["conflicts"], 1)
        self.assertEqual(self.profile.snapshot()["facts"][0]["conflicts"][0]["value"], "Vim")
        self.revision(proposal["id"], "preferences.editor", "Neovim")
        with self.db.connect() as c:
            before = c.execute("SELECT count(*) FROM memory_proposal_revisions").fetchone()[0]
            original = c.execute(
                "SELECT key,value,quote FROM memory_proposals WHERE id=?", (proposal["id"],)
            ).fetchone()
        self.assertEqual(snapshot(self.app)["memory"]["conflicts"], 0)
        self.assertEqual(self.profile.snapshot()["facts"][0]["conflicts"], [])
        with self.db.connect() as c:
            self.assertEqual(
                c.execute("SELECT count(*) FROM memory_proposal_revisions").fetchone()[0], before
            )
        self.assertEqual(tuple(original), ("preferences.editor", "Vim", self.quote))

    def test_revised_key_moves_profile_conflict_to_effective_memory(self):
        self.profile.update("preferences.editor", "Vim", token(None))
        self.profile.update("projects.jarvis", "Build a personal assistant", token(None))
        proposal = self.proposal("projects.jarvis", "Another project description")
        self.revision(proposal["id"], "preferences.editor", "Neovim")
        facts = {fact["key"]: fact for fact in self.profile.snapshot()["facts"]}
        self.assertEqual(facts["projects.jarvis"]["conflicts"], [])
        self.assertEqual(
            facts["preferences.editor"]["conflicts"],
            [
                {
                    "id": proposal["id"],
                    "value": "Neovim",
                    "record_id": self.record_id,
                    "quote": self.quote,
                }
            ],
        )
        self.assertEqual(snapshot(self.app)["memory"]["conflicts"], 1)

    def test_overview_compares_effective_keys_and_distinct_values_between_drafts(self):
        first = self.proposal("draft.first", "Original one")
        second = self.proposal("draft.second", "Original two")
        self.revision(first["id"], "preferences.editor", "Neovim")
        self.revision(second["id"], "preferences.editor", "Vim")
        self.assertEqual(snapshot(self.app)["memory"]["conflicts"], 1)
        self.revision(second["id"], "preferences.editor", "Neovim")
        self.assertEqual(snapshot(self.app)["memory"]["conflicts"], 0)

    def test_approved_revision_keeps_quote_and_retired_source_is_still_flagged(self):
        proposal = self.proposal("draft.editor", "Vague editor value")
        self.revision(proposal["id"], "preferences.editor", "Neovim")
        effective = self.imports.store.proposals()[0]
        self.imports.store.review(effective["id"], "approve", effective["review_token"])
        fact = self.profile.snapshot()["facts"][0]
        self.assertEqual(fact["key"], "preferences.editor")
        self.assertEqual(fact["value"], "Neovim")
        self.assertEqual(fact["source"], "approved_import:" + proposal["id"])
        self.assertEqual(fact["evidence"]["record_id"], self.record_id)
        self.assertEqual(fact["evidence"]["quote"], self.quote)
        self.assertTrue(fact["evidence_current"])
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',json('true')) WHERE id=?",
                (self.record_id,),
            )
        self.assertFalse(self.profile.snapshot()["facts"][0]["evidence_current"])
        self.assertEqual(snapshot(self.app)["memory"]["sources_needing_review"], 1)
        self.assertEqual(self.db.list_memories(current_only=True), [])
