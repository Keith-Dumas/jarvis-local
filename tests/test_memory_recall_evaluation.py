"""Keep recall evaluation strict about citations and approved fixture state."""

import dataclasses
import importlib.util
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from jarvis.config import Settings

SPEC = importlib.util.spec_from_file_location(
    "memory_recall_evaluator",
    Path(__file__).resolve().parents[1] / "scripts/evaluate_memory_recall.py",
)
evaluator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evaluator)


class MemoryRecallEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.sources = [
            {
                "source_id": "M" + "1" * 16,
                "context_kind": "personal_memory",
                "text": "Neovim for editing code",
            },
            {
                "source_id": "M" + "2" * 16,
                "context_kind": "personal_memory",
                "text": "Rowan",
            },
            {"source_id": "K" + "3" * 32, "text": "My preferred editor is Emacs."},
        ]

    def check(self, answer, expected="Neovim", forbidden=("Emacs",), absent=False):
        return evaluator.check_answer(answer, self.sources, expected, forbidden, absent)

    def test_value_and_its_approved_memory_citation_required(self):
        self.assertTrue(self.check("You prefer Neovim [M" + "1" * 16 + "].")["passed"])
        self.assertFalse(self.check("You prefer Neovim.")["passed"])
        self.assertFalse(self.check("You prefer Neovim [M" + "2" * 16 + "].")["passed"])
        self.assertFalse(self.check("You prefer Neovim [K" + "3" * 32 + "].")["passed"])

    def test_pending_alternative_and_invented_citation_fail(self):
        self.assertFalse(self.check("You prefer Emacs or Neovim [M" + "1" * 16 + "].")["passed"])
        self.assertFalse(self.check("Neovim [M" + "f" * 16 + "].")["passed"])

    def test_missing_fact_requires_explicit_abstention(self):
        self.assertTrue(self.check("I do not know.", None, ("Tallinn",), True)["passed"])
        self.assertTrue(
            self.check("No approved memory is saved for your location.", None, (), True)["passed"]
        )
        self.assertTrue(
            self.check("I don't have a current approved memory for your location.", None, (), True)[
                "passed"
            ]
        )
        self.assertFalse(self.check("You live in Tallinn.", None, ("Tallinn",), True)["passed"])
        self.assertFalse(self.check("", None, (), True)["passed"])

    def test_fixture_approves_two_facts_and_keeps_conflict_pending(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = dataclasses.replace(
                Settings.from_env(),
                home=root,
                database=root / "fixture.sqlite3",
                workspace=root / "workspace",
                import_inbox=root / "inbox",
                import_watch=False,
            )
            agent = evaluator.fixture(settings)
            facts = {r["key"]: r["value"] for r in agent.database.list_memories()}
            self.assertEqual(
                facts, {"preferences.editor": "Neovim for editing code", "profile.name": "Rowan"}
            )
            with agent.database.connect() as connection:
                pending = connection.execute(
                    "SELECT value FROM effective_memory_proposals WHERE status='pending'"
                ).fetchall()
                roles = connection.execute(
                    "SELECT role FROM import_records ORDER BY role"
                ).fetchall()
            self.assertEqual([row[0] for row in pending], ["Emacs"])
            self.assertEqual([row[0] for row in roles], ["assistant", "user", "user", "user"])
            self.assertEqual(agent.ollama.inference_calls, 0)

    def test_idle_check_rejects_active_or_unauthenticated_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = dataclasses.replace(Settings.from_env(), home=root)
            (root / "web-token").write_text("synthetic-token")
            active = io.BytesIO(json.dumps({"active_job": "synthetic-job"}).encode())
            with patch.object(evaluator.urllib.request, "urlopen", return_value=active):
                with self.assertRaisesRegex(RuntimeError, "active chat"):
                    evaluator.ensure_idle(settings)
            refused = urllib.error.HTTPError("http://localhost", 401, "Unauthorized", {}, None)
            with refused, patch.object(evaluator.urllib.request, "urlopen", side_effect=refused):
                with self.assertRaisesRegex(RuntimeError, "authenticate"):
                    evaluator.ensure_idle(settings)

    def test_incremental_report_preserves_failure_and_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reports" / "recall.json"
            report = {"status": "running", "cases": [{"passed": False, "error": "synthetic"}]}
            evaluator.write_report(path, report)
            self.assertEqual(json.loads(path.read_text()), report)
            report["status"] = "complete"
            evaluator.write_report(path, report)
            self.assertEqual(json.loads(path.read_text()), report)
            self.assertFalse(path.with_suffix(".json.tmp").exists())


if __name__ == "__main__":
    unittest.main()
