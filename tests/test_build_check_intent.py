"""Continue in chat should only request checks for the selected file."""

import json
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

import test_release
from test_selected_edit import CMD, NAME, SOURCE, draft, proposal
from test_task_tools import action, step

from jarvis.build_checks import BuildCheck
from jarvis.task_tools import coding_task

TOOLS = {"read_file", "write_file", "run_command"}
RUN = ["python3", NAME]


class EditIntent(unittest.TestCase):
    def task(self, text, path=NAME, tools=TOOLS, commands=("python3", "rustc")):
        return coding_task(draft(text, path), tools, commands)

    def test_mentions_are_not_check_requests(self):
        for text in (
            "Update the run button colour.",
            "Fix the check button label.",
            "Add a test for the new feature.",
            "Rename verify() to run().",
            "Move the compile button after the test suite.",
            "Add a checkbox and run button.",
            "Change the output label and verify the output label spelling.",
            'Change the title to "Save, then run it. Ready!"',
            "Insert “Update it. Execute the script.” into the help text.",
            "Change the help string to 'Press Save and run it.'",
            "Update the download and execute it later if needed.",
            "Change the syntax highlighting and check the comments.",
            "Update the code and run the other script.",
            "Add a command to print its output.",
        ):
            with self.subTest(text=text):
                task = self.task(text)
                self.assertNotIn("run_command", task.names)
                self.assertFalse(task.run_requested)
        task = self.task("Change the title.", path="Update and run it. Now.py")
        self.assertNotIn("run_command", task.names)

    def test_explicit_runtime_and_output_requests(self):
        for text in (
            "Update and run it.",
            "Update its title and execute it.",
            "Update its title. Then execute this script.",
            "Fix the label and test the updated file.",
            "Fix the issue. Verify the output.",
            "Update the run button, then run this program to check its output.",
            "Change the sum. Verify that it prints 55.",
        ):
            with self.subTest(text=text):
                task = self.task(text)
                self.assertIn("run_command", task.names)
                self.assertTrue(task.run_requested)
                self.assertEqual(task.check_argv(NAME), RUN)
                self.assertFalse(task.fixed_steps)
                self.assertIsNone(task.host_operation())

    def test_syntax_only_does_not_allow_program_execution(self):
        for text in (
            "Update the title and check syntax.",
            "Update the run button, then check its Python syntax.",
            "Update this. Run a syntax check only.",
            "Update the title. Only check syntax.",
            "Fix the check button then py_compile.",
            "Edit the script. Compile it.",
        ):
            with self.subTest(text=text):
                task = self.task(text)
                self.assertIn("run_command", task.names)
                self.assertFalse(task.run_requested)
                task.saved[NAME] = 1
                self.assertEqual(task.check_argv(NAME), CMD)
                self.assertTrue(task.continuation_error("run_command", {"argv": RUN}, None))

    def test_denials_and_scope_still_win(self):
        for text in (
            "Update, then run it. No commands.",
            "Update and run it. Actually, don't run it.",
            "Change it and verify the output without running it.",
            "Fix and test it. Avoid executing it.",
        ):
            with self.subTest(text=text):
                self.assertNotIn("run_command", self.task(text).names)
        for options in (
            {"tools": {"read_file", "run_command"}},
            {"tools": {"read_file", "write_file"}},
            {"commands": ()},
            {"path": "demo.js"},
            {"path": "-option.py"},
            {"path": "@example.py"},
        ):
            self.assertNotIn("run_command", self.task("Update and execute it.", **options).names)
        rust = self.task("Update and compile.", path="main.rs")
        self.assertEqual(rust.check_argv("main.rs"), ["rustc", "main.rs"])

    def test_combined_checks_need_success_for_each_revision(self):
        task = self.task("Update this script, then check syntax and run it.")
        task.saved[NAME] = 1
        self.assertEqual(task.continuation_step(), "run_command")
        self.assertEqual(task.check_argv(NAME), CMD)
        task.checks.append(BuildCheck("compile", NAME, False, False, ""))
        self.assertEqual(task.continuation_step(), "read_file")
        self.assertTrue(task.continuation_error("run_command", {"argv": RUN}, None))
        task.checks[:] = [BuildCheck("compile", NAME, True, False, "")]
        self.assertEqual(task.continuation_step(), "run_command")
        self.assertEqual(task.check_argv(NAME), RUN)
        self.assertNotIn(NAME, task.retry())
        task.checks.append(BuildCheck("script", NAME, True, False, ""))
        self.assertIsNone(task.continuation_step())
        self.assertTrue(task.continuation_error("run_command", {"argv": RUN}, None))


class CombinedChecks(test_release.Fixture):
    def check_edit(self, commands, approvals):
        (self.workspace / NAME).parent.mkdir()
        (self.workspace / NAME).write_text(SOURCE)
        self.agent.settings = replace(self.settings, max_tool_rounds=8)
        self.approve = Mock(side_effect=approvals)
        replies = iter(
            [
                step(action("read_file", path=NAME)),
                proposal(),
                *(step(action("run_command", argv=cmd)) for cmd in commands),
                step(text="Done."),
                step(text="Done."),
            ]
        )
        self.results = []

        def stream(model, messages, tools, cancel):
            if messages[-1]["role"] == "tool":
                self.results.append(json.loads(messages[-1]["content"]))
            yield {"message": next(replies), "done": True}

        with (
            patch.object(self.provider, "chat_stream", side_effect=stream),
            patch("jarvis.tools.CommandSandbox.run", return_value={"returncode": 0}) as run,
        ):
            answer = self.agent.ask(
                draft("Update this script. Check syntax then run it."),
                self.agent.new_conversation(),
                self.approve,
            )
        return answer, [c.args[0] for c in run.call_args_list]

    def test_two_separate_checks_and_approvals(self):
        answer, commands = self.check_edit([CMD, RUN], [True, True, True])
        self.assertEqual(commands, [CMD, RUN])
        self.assertEqual(
            [c.args[0] for c in self.approve.call_args_list],
            ["write_file", "run_command", "run_command"],
        )
        self.assertIn("separate approval", self.results[2]["next_step"])
        self.assertEqual(self.results[2]["argv"], RUN)
        self.assertIn("Script run finished", answer)
        self.assertNotIn("still missing", answer)

    def test_declining_runtime_stops_after_compile(self):
        answer, commands = self.check_edit([CMD, RUN], [True, True, False])
        self.assertEqual(commands, [CMD])
        self.assertIn("declined", answer)
        self.assertIn("still missing", answer)

    def test_a_syntax_check_alone_does_not_satisfy_the_request(self):
        answer, commands = self.check_edit([CMD], [True, True])
        self.assertEqual(commands, [CMD])
        self.assertIn("still missing", answer)

    def test_cannot_skip_compile_or_change_the_target(self):
        answer, commands = self.check_edit(
            [RUN, CMD, ["python3", "other.py"], ["python3", NAME, "other"]], [True, True]
        )
        self.assertEqual(commands, [CMD])
        self.assertIn("still missing", answer)
