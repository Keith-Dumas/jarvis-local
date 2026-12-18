"""The synthetic answer harness separates software checks from model judgment."""

import dataclasses
import importlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.config import Settings
from jarvis.ollama import OllamaError

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    evaluator = importlib.import_module("evaluate_answer_quality")


class AnswerQualityEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="jarvis-evaluator-tests-")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.sentinel = root / "personal-database-do-not-open"
        self.sentinel.write_bytes(b"Synthetic sentinel: not a SQLite database")
        self.actual = dataclasses.replace(
            Settings.from_env(),
            home=root,
            database=self.sentinel,
            workspace=root / "personal-workspace",
            import_inbox=root / "personal-inbox",
            import_watch=False,
        )
        self.cases = {case.id: case for case in evaluator.CASES}

    def test_fixed_catalog_has_48_distinct_cases_and_identical_ten_case_model_subset(self):
        self.assertEqual(len(self.cases), 48)
        self.assertEqual(evaluator.FIXTURE_VERSION, "answer-quality-v1")
        subset = evaluator.select_cases("model")
        self.assertEqual(len(subset), 10)
        self.assertEqual(
            {case.id for case in subset},
            {
                "instagram_owner",
                "facebook_owner",
                "chatgpt_user",
                "github_repository",
                "dated_messages",
                "conflicting_messages",
                "missing_imported_evidence",
                "project_scope",
                "followup_fresh",
                "tool_failure",
            },
        )
        self.assertGreaterEqual(
            len({record.platform for record in evaluator.synthetic_records().values()}), 6
        )
        self.assertTrue(
            {
                "profile_correction",
                "pending_memory",
                "eligibility",
                "project_scope",
                "followup",
                "dates",
            }.issubset({case.category for case in self.cases.values()})
        )

    def test_all_48_fixed_cases_satisfy_software_invariants_without_model_or_live_database(self):
        before = self.sentinel.read_bytes()
        with patch.object(
            evaluator.OllamaClient, "models", side_effect=AssertionError("Network forbidden")
        ):
            for case in self.cases.values():
                with self.subTest(case=case.id):
                    result = evaluator.trial(self.actual, case, "synthetic-probe")
                    self.assertTrue(result["deterministic_passed"], result["deterministic_checks"])
                    self.assertIsNone(result["error"])
                    self.assertEqual(result["inference_calls"], 0)
                    self.assertEqual(result["turn_status"], "complete")
                    if case.expected_mode:
                        self.assertEqual(result["probe_calls"], 0)
                    else:
                        self.assertIsNone(result["answer_observations"])
        self.assertEqual(self.sentinel.read_bytes(), before)
        self.assertFalse(self.actual.workspace.exists())
        self.assertFalse(self.actual.inbox.exists())

    def test_marker_observations_expose_unsupported_citations_without_truth_score(self):
        source = {"source_id": "K" + "1" * 16, "text": "Exact synthetic quotation."}
        answer = 'It says "Exact synthetic quotation." [K' + "1" * 16 + "] and [K" + "f" * 16 + "]."
        result = evaluator.answer_observations(answer, [source], self.cases["instagram_owner"])
        self.assertEqual(result["unsupported_citation_labels"], ["K" + "f" * 16])
        self.assertEqual(result["supplied_citation_count"], 1)
        self.assertTrue(result["quoted_spans"][0]["exact_substring_of_supplied_source"])
        self.assertEqual(result["human_review"]["status"], "not_reviewed")
        self.assertNotIn("passed", result)
        self.assertNotIn("truth_score", result)

    def test_quote_fidelity_is_exact_and_caution_mentions_are_not_automatic_failures(self):
        case = self.cases["missing_imported_evidence"]
        source = {"source_id": "K" + "a" * 16, "text": "Use UTF-8, not ASCII."}
        result = evaluator.answer_observations(
            'No evidence says swordfish. "Use utf-8, not ASCII."', [source], case
        )
        self.assertTrue(result["caution_term_mentions"]["swordfish"])
        self.assertFalse(result["quoted_spans"][0]["exact_substring_of_supplied_source"])
        self.assertIn("human review", result["quote_check_scope"])
        self.assertNotIn("passed", result)

    def test_failed_read_tool_is_returned_and_persisted_as_failure(self):
        result = evaluator.trial(self.actual, self.cases["tool_failure"], "synthetic-probe")
        self.assertTrue(result["deterministic_passed"])
        self.assertEqual(result["probe_calls"], 2)
        self.assertEqual(result["inference_calls"], 0)
        tool = result["tool_outcomes"][0]
        self.assertEqual(tool["name"], "read_file")
        self.assertFalse(tool["result"]["ok"])
        persisted = [
            message for message in result["persisted_turn_messages"] if message["role"] == "tool"
        ]
        self.assertEqual(len(persisted), 1)
        self.assertFalse(json.loads(persisted[0]["content"])["ok"])

    def test_live_provider_errors_remain_visible_with_partial_output_and_failed_turn(self):
        class BrokenProvider:
            def chat_stream(self, *args):
                yield {"message": {"content": "Partial synthetic answer"}, "done": False}
                raise OllamaError("Synthetic provider failure")

        with patch.object(evaluator, "OllamaClient", return_value=BrokenProvider()):
            result = evaluator.trial(
                self.actual, self.cases["instagram_owner"], "synthetic-live", live=True
            )
        self.assertFalse(result["deterministic_passed"])
        self.assertEqual(result["turn_status"], "error")
        self.assertEqual(result["error"]["type"], "OllamaError")
        self.assertEqual(result["inference_calls"], 1)
        self.assertEqual(result["answer"], "")
        self.assertTrue(
            any(
                message["content"] == "Partial synthetic answer"
                for message in result["persisted_turn_messages"]
            )
        )
        self.assertEqual(result["answer_observations"]["human_review"]["status"], "not_reviewed")

    def test_live_provider_inputs_preserve_prompt_and_read_only_tool_policy(self):
        class LocalProvider:
            def chat_stream(self, *args):
                yield {"message": {"content": "Synthetic actual-provider answer"}, "done": True}

        with patch.object(evaluator, "OllamaClient", return_value=LocalProvider()):
            result = evaluator.trial(
                self.actual, self.cases["project_scope"], "synthetic-live", live=True
            )
        self.assertTrue(result["deterministic_passed"])
        self.assertEqual(
            result["provider_inputs"][0][-1]["content"], self.cases["project_scope"].prompt
        )
        self.assertEqual(result["inference_calls"], 1)
        self.assertIn("human_review", result["answer_observations"])
        # No answer quality is inferred from a nonempty response or passed routing checks.
        self.assertFalse(any(result["answer_observations"]["expected_term_mentions"].values()))

    def test_case_selection_rejects_unknown_or_nonselected_ids_and_preserves_fixed_order(self):
        self.assertEqual(
            [case.id for case in evaluator.select_cases("all", ["memory_name", "instagram_owner"])],
            ["instagram_owner", "memory_name"],
        )
        with self.assertRaisesRegex(ValueError, "Unknown case IDs"):
            evaluator.select_cases("all", ["made_up_case"])
        with self.assertRaisesRegex(ValueError, "Unknown case IDs"):
            evaluator.select_cases("model", ["memory_name"])

    def test_cli_deterministic_report_has_no_model_accuracy_claim_or_personal_reads(self):
        report_path = Path(self.temp.name) / "report.json"
        with (
            patch.object(evaluator.Settings, "from_env", return_value=self.actual),
            patch.object(
                evaluator, "ensure_idle", side_effect=AssertionError("No live service allowed")
            ),
            patch("sys.stdout", new=io.StringIO()),
        ):
            report = evaluator.main(
                [
                    "--models",
                    "not-installed",
                    "--cases",
                    "followup_unresolved",
                    "memory_name",
                    "--report",
                    str(report_path),
                    "--require-pass",
                ]
            )
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["summary"]["deterministic_passed"], 2)
        self.assertIsNone(report["summary"]["truth_score"])
        self.assertEqual(report["summary"]["model_answers_requiring_human_review"], 0)
        self.assertFalse(report["personal_database_opened"])
        self.assertFalse(report["personal_database_mutated"])
        self.assertEqual(json.loads(report_path.read_text()), report)
        self.assertEqual(self.sentinel.read_bytes(), b"Synthetic sentinel: not a SQLite database")

    def test_live_busy_skip_is_reported_and_require_pass_does_not_mask_it(self):
        report_path = Path(self.temp.name) / "skipped-report.json"

        class Installed:
            def models(self):
                return ["synthetic-live"]

        with (
            patch.object(evaluator.Settings, "from_env", return_value=self.actual),
            patch.object(evaluator, "ensure_idle"),
            patch.object(evaluator, "OllamaClient", return_value=Installed()),
            patch.object(evaluator, "wait_for_live_readiness", return_value={"ready": False}),
            patch("sys.stdout", new=io.StringIO()),
        ):
            with self.assertRaises(SystemExit) as raised:
                evaluator.main(
                    [
                        "--mode",
                        "live",
                        "--models",
                        "synthetic-live",
                        "--cases",
                        "instagram_owner",
                        "--report",
                        str(report_path),
                        "--require-pass",
                    ]
                )
        self.assertEqual(raised.exception.code, 1)
        report = json.loads(report_path.read_text())
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["cases"][0]["status"], "skipped")
        self.assertEqual(report["summary"]["deterministic_passed"], 0)
        self.assertIsNone(report["summary"]["truth_score"])


if __name__ == "__main__":
    unittest.main()
