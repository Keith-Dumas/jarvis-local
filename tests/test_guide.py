import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from jarvis import cli


class GuideTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.lab = self.root / "model-lab"
        self.python = self.lab / "venv" / "bin" / "python"
        self.runner = self.lab / "bin" / "predict.py"
        self.python.parent.mkdir(parents=True)
        self.runner.parent.mkdir()
        self.python.symlink_to(sys.executable)
        env = patch.dict(
            os.environ,
            {
                "HOME": str(self.root),
                "JARVIS_HOME": str(self.root / "data"),
                "JARVIS_WORKSPACE": str(self.root / "workspace"),
                "JARVIS_MODEL_LAB_HOME": str(self.lab),
            },
        )
        env.start()
        self.addCleanup(env.stop)

    def call(self, *args):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors), self.assertRaises(SystemExit) as end:
            cli.main(["guide", *args])
        self.assertFalse((self.root / "data").exists())
        self.assertFalse((self.root / "workspace").exists())
        return end.exception.code, output.getvalue(), errors.getvalue()

    def test_commands_are_suggestions_and_input_is_passed_literally_on_stdin(self):
        self.runner.write_text(
            "import sys, json\n"
            "assert sys.flags.ignore_environment and sys.argv[1:] == ['--task', 'support']\n"
            "assert sys.stdin.buffer.read().decode() == 'Archive originals? $(echo café)'\n"
            "print(json.dumps({'task':'support','prediction':'jarvis backup --library'}))\n"
        )
        status, text, errors = self.call("Archive originals? $(echo café)")
        self.assertEqual((status, errors), (0, ""))
        self.assertTrue(text.startswith("jarvis backup --library\n"))
        self.assertIn("Running this command creates", text)

    def test_screen_lookup_and_abstention(self):
        self.runner.write_text(
            "import sys, json\n"
            "assert sys.argv[1:] == ['--task', 'routing']\n"
            "label = 'library.ocr' if sys.stdin.read() == 'scan' else 'ABSTAIN'\n"
            "print(json.dumps({'task':'routing','prediction':label}))\n"
        )
        self.assertIn("Library → Images / PDFs", self.call("--ui", "scan")[1])
        status, text, errors = self.call("--ui", "unknown")
        self.assertEqual((status, errors), (0, ""))
        self.assertIn("could not match", text)

    def test_invalid_wrong_task_and_extra_output_fail_closed(self):
        for raw in (
            b'{"task":"routing","prediction":"jarvis doctor"}',
            b'{"task":"support","prediction":"sensitive marker"}',
            b'{"task":"support","prediction":[]}',
            b'{"task":"support","prediction":"jarvis doctor","detail":"sensitive marker"}',
            b"[]",
            b"sensitive marker\xff",
            b"x" * 1025,
        ):
            with self.subTest(raw=raw[:60]):
                self.runner.write_text(f"import sys\nsys.stdout.buffer.write({raw!r})\n")
                status, out, error = self.call("which command?")
                self.assertEqual((status, out), (1, ""))
                self.assertIn("unrecognized suggestion", error)
                self.assertNotIn("sensitive marker", error)

    def test_missing_install_busy_and_other_failure(self):
        status, out, error = self.call("which command?")
        self.assertEqual((status, out), (1, ""))
        self.assertIn("Install the local", error)
        for code, expected in ((75, "model is busy"), (1, "could not load or run")):
            with self.subTest(code=code):
                self.runner.write_text(
                    f"import sys\nprint('sensitive marker', file=sys.stderr)\nsys.exit({code})\n"
                )
                status, out, error = self.call("which command?")
                self.assertEqual((status, out), (1, ""))
                self.assertIn(expected, error)
                self.assertNotIn("sensitive marker", error)

    def test_bad_question_and_timeout(self):
        self.runner.touch()
        for question in ("  ", "q" * 1001, "🦉" * 600):
            with self.subTest(length=len(question)), patch("jarvis.guide.subprocess.run") as run:
                self.assertEqual(self.call(question)[0], 2)
                run.assert_not_called()
        with patch(
            "jarvis.guide.subprocess.run", side_effect=subprocess.TimeoutExpired("test", 120)
        ):
            status, output, errors = self.call("question")
        self.assertEqual((status, output), (1, ""))
        self.assertIn("timed out", errors)


if __name__ == "__main__":
    unittest.main()
