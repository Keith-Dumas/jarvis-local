"""Local syntax screening of synthetic agent replies. No model, network or workspace actions."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_cloud_team

from jarvis import agent_lead, agent_syntax

TASK = "Write a Python function for the sum of a sequence. Return only the source."
GOOD = "def total(items):\n    return sum(items)"
BROKEN = "def broken(items)\n  return sum(items)"


class Parser(unittest.TestCase):
    def test_parse_never_evaluates_generated_text(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "never"
            answer = f"open({str(marker)!r}, 'w').close()\nraise SystemExit(2)"
            self.assertTrue(agent_syntax.python_answer(TASK, answer))
            self.assertFalse(marker.exists())

    def test_single_python_fence_and_raw_source_only(self):
        task = "Create example.py"
        self.assertTrue(agent_lead.python_implementation(task))
        self.assertIsNone(agent_syntax.python_answer(task, "Here are some ideas."))
        self.assertTrue(agent_syntax.python_answer(task, "Source\n```python\n" + GOOD + "\n```"))
        self.assertFalse(agent_syntax.python_answer(task, "```py\n" + BROKEN + "\n```"))
        self.assertFalse(agent_syntax.python_answer(TASK, "# empty module"))
        self.assertFalse(agent_syntax.python_answer(TASK, "def bad():\0"))

    def test_ambiguous_and_oversized_answers_are_skipped(self):
        with patch.object(agent_syntax.subprocess, "run") as run:
            for text in (
                "```python\npass\n```\n```python\npass\n```",
                "```text\npass\n```",
                "```python\npass",
                "🌿" * 17000,
                "x" * 70000,
                "\udfff",
            ):
                self.assertIsNone(agent_syntax.python_answer(TASK, text))
            run.assert_not_called()
        for task in (
            "Explain a Python bug.",
            "Write Rust code.",
            "Write a plan for a Python file. No code.",
            "Write a Python program with an intentional syntax error.",
        ):
            self.assertFalse(agent_lead.python_implementation(task))

    def test_parser_failure_is_never_evidence_of_a_pass_or_a_failure(self):
        for error in (OSError(), subprocess.TimeoutExpired("python", 0.5)):
            with patch.object(agent_syntax.subprocess, "run", side_effect=error):
                self.assertIsNone(agent_syntax.python_answer(TASK, GOOD))


class Collaboration(test_cloud_team.TeamFixture):
    def complete_task(self, mine, peer, final, *, task=TASK, mode="lead", **opts):
        self.laptop.side_effect = [dict(answer=mine), dict(answer=final)]
        self.worker.return_value = {"answer": peer}
        if mode == "lead":
            opts.setdefault("lead_style", "auto")
        key = self.team.start(task, mode, ["spruce"], **opts)["id"]
        job = self.complete(key)
        self.assertEqual(job["status"], "done", job.get("error"))
        self.post.assert_not_called()
        self.phone.assert_not_called()
        return job

    def test_invalid_peer_excluded_and_private_candidate_preserved_for_review(self):
        result = self.complete_task(GOOD, BROKEN, GOOD)
        self.assertEqual(result["invalid_python_drafts"], 1)
        self.assertEqual(result["python_syntax"], "parsed")
        self.assertEqual(result["lead_checks"]["usable"], 0)
        self.assertIn("behavior untested", result["stage"])
        self.assertEqual(result["answer"], GOOD)
        self.assertEqual(result["results"][1]["answer"], BROKEN)
        self.assertIn(json.dumps(GOOD), self.laptop.call_args.args[0])
        self.assertNotIn("def broken", self.laptop.call_args.args[0])
        self.assertNotIn("def total", self.worker.call_args.args[1])
        self.worker.assert_called_once()

    def test_bad_private_draft_omitted_and_final_failure_is_visible(self):
        result = self.complete_task(BROKEN, GOOD, "def f(:")
        self.assertEqual(result["laptop_check_reason"], "syntax")
        self.assertNotIn("def broken", json.dumps(result) + str(self.laptop.call_args))
        self.assertIn(json.dumps(GOOD), self.laptop.call_args.args[0])
        self.assertEqual(result["python_syntax"], "failed")
        self.assertIn("syntax check failed", result["stage"])
        self.assertEqual(self.laptop.call_count, 2)
        self.worker.assert_called_once()

    def test_two_broken_parallel_drafts_leave_a_fresh_final_pass(self):
        result = self.complete_task(BROKEN, BROKEN, GOOD, mode="parallel")
        self.assertEqual(result["invalid_python_drafts"], 2)
        self.assertNotIn("def broken", str(self.laptop.call_args))
        self.assertEqual(result["answer"], GOOD)
        self.assertTrue(self.laptop.call_args.kwargs["final"])
        self.worker.assert_called_once()

    def test_cache_prefix_survives_a_coding_review_with_delivery_guide(self):
        task = "Create an example.py script in Python."
        code = "```python\n" + GOOD + "\n```"
        result = self.complete_task(code, code, code, task=task)
        self.assertEqual(result["python_syntax"], "parsed")
        draft, review = self.laptop.call_args_list
        self.assertEqual(draft.kwargs["guide"], review.kwargs["guide"])
        self.assertTrue(review.args[0].startswith(task))
        self.assertIn("No tool has run", review.args[0])

    def test_workspace_proposals_and_non_code_tasks_are_outside_syntax_checks(self):
        with patch.object(agent_syntax, "python_answer", side_effect=AssertionError):
            self.complete_task(GOOD, BROKEN, GOOD, mode="parallel", allow_tools=True)
            self.complete_task(GOOD, BROKEN, GOOD, mode="parallel", task="Explain the Python bug")
            self.complete_task(
                GOOD, BROKEN, GOOD, mode="parallel", checked_pcs={"spruce": "private-revision"}
            )

    def test_agreement_on_code_output_gets_a_bounded_review(self):
        task = "Trace this Python function on the empty input. Return only a JSON array."
        result = self.complete_task("[0]", "[0]", "[]", task=task, deadline_s=120)
        self.assertEqual(result["answer"], "[]")
        self.assertFalse(result["lead_checks"]["agreement"])
        self.assertEqual(result["lead_checks"]["matched_laptop"], 1)
        draft, final = self.laptop.call_args_list
        self.assertTrue(final.kwargs["final"])
        self.assertGreater(final.kwargs["deadline"], draft.kwargs["deadline"])
        self.assertIn("boundary case", final.args[0])
        self.worker.assert_called_once()

    def test_small_reply_cap_preserves_agreement_shortcut(self):
        task = "Trace this Python function. Return only a JSON array."
        self.worker.return_value = {"answer": "[1]"}
        self.laptop.return_value = {"answer": "[1]", "token_limit": 128}
        key = self.team.start(task, "lead", ["spruce"], lead_style="auto")["id"]
        job = self.complete(key)
        self.assertTrue(job["lead_checks"]["agreement"])
        self.laptop.assert_called_once()
