"""Offline preflight for the real Qwen tool-calling benchmark."""

import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.tools import ToolExecutor

PROBE = runpy.run_path(str(Path(__file__).parents[1] / "scripts/verify_native_tools.py"))
prepare = PROBE["prepare_probes"]


class ProbeTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.executor = ToolExecutor(Path(root.name), None, None, inbox=object())
        self.executor.bind_security(lambda _: {})

    def test_complete_catalog_has_valid_examples(self):
        cases = prepare(self.executor)
        self.assertEqual(
            {name for name, _, req in cases if req}, set(self.executor.catalog_access())
        )
        self.assertEqual({name for name, _, req in cases if not req}, set(PROBE["QUESTIONS"]))
        with patch.dict(PROBE["FIXTURES"], {"read_page": {}}):
            with self.assertRaisesRegex(ValueError, "read_page"):
                prepare(self.executor)

    def test_repeat_only_requested_tools(self):
        cases = prepare(self.executor, ["read_page", "inbox_search", "frame_prompt"])
        self.assertEqual(
            {name for name, _, _ in cases}, {"read_page", "inbox_search", "frame_prompt"}
        )
        self.assertEqual(len(cases), 4)
        with self.assertRaisesRegex(ValueError, "unknown_tool"):
            prepare(self.executor, ["unknown_tool"])
