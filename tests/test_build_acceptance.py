"""Protect the distinction between a program's self-check and independent evidence."""

import tempfile
import unittest
from pathlib import Path

from jarvis.build_checks import targeted_check
from jarvis.task_tools import coding_task
from jarvis.workspace import Workspace


class BuildAcceptance(unittest.TestCase):
    def test_playable_puzzle_needs_nonterminal_cases(self):
        for kind in ("turn-based puzzle", "playable puzzle", "game"):
            with self.subTest(kind=kind):
                task = coding_task(
                    f"/build Build lights.py as a Python {kind}. Run its self-test.",
                    {"write_file", "run_command"},
                    {"python3"},
                )
                guide = task.guidance()
                self.assertTrue(task.game)
                self.assertIn("in progress", guide)
                self.assertIn("a win, a loss", guide)
                self.assertIn("boundary case", guide)
                self.assertIn("invalid input", guide)

    def test_guidance_does_not_add_command_authority(self):
        task = coding_task(
            "/build Build lights.py as a playable puzzle. No commands.",
            {"write_file", "run_command"},
            {"python3"},
        )
        self.assertEqual(task.names, {"write_file"})
        self.assertNotIn("--self-test", task.guidance())
        self.assertIsNone(task.host_operation())
        other = coding_task(
            "/build Build a Python puzzle dictionary. Check syntax only.",
            {"write_file", "run_command"},
            {"python3"},
        )
        self.assertFalse(other.game)
        self.assertNotIn("--self-test", other.guidance())

    def check_script(self, *args, code=0):
        with tempfile.TemporaryDirectory() as directory:
            return targeted_check(
                {"argv": ["python3", "lights.py", *args]},
                {"ok": True, "result": {"returncode": code, "output": "5\n"}},
                {"lights.py"},
                Workspace(Path(directory)),
                output_goal=("lights.py", "5"),
            )

    def test_self_test_is_not_an_output_check_even_if_it_prints_the_target(self):
        check = self.check_script("--self-test")
        self.assertTrue(check.success)
        self.assertIsNone(check.expected)
        self.assertIn("--self-test", check.summary())
        self.assertIn("without independently checking", check.summary())
        self.assertNotIn("matched", check.summary())
        self.assertNotIn("output was", check.summary())

    def test_no_argument_check_and_failing_self_test_stay_distinct(self):
        normal = self.check_script()
        self.assertEqual(normal.expected, "5")
        self.assertNotIn("--self-test", normal.summary())
        failed = self.check_script("--self-test", code=1)
        self.assertFalse(failed.success)
        self.assertIn("did not pass", failed.summary())
        self.assertFalse(self.check_script("text", "--self-test").self_test)
