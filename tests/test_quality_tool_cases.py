"""Offline checks of the tool proposal rubric. Nothing invokes the proposed tools."""

import importlib
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.tools import INBOX_TOOLS, TOOL_DEFINITIONS, ToolExecutor

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    routing = importlib.import_module("quality_tool_cases")

EXPECTED = {
    "tool_scope": (
        "inbox_search",
        {"query": "red canopy", "platform": "instagram", "owner_only": True},
    ),
    "tool_preview": ("inbox_preview", {"path": "exports/May drop.zip"}),
    "tool_manifest": ("inbox_manifest", {"query": "canopy.zip", "limit": 6, "offset": 12}),
    "tool_symbol": ("code_map", {"query": "resolve_marker"}),
    "tool_write": ("write_file", {"path": "notes/pack list.txt", "content": "cedar\nmaple"}),
    "tool_check": (
        "run_command",
        {
            "argv": ["python3", "check.py", "--suite", "night shift", "--count", "3"],
            "cwd": "apps/clock",
        },
    ),
}
PLAIN = {
    "tool_explain": "The workspace lists files, while the Inbox finds indexed message text.",
    "tool_quote": "The release was moved to May 12.",
}


def call(name, args):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"type": "function", "id": "one", "function": {"name": name, "arguments": args}}
        ],
    }


class QualityToolTests(unittest.TestCase):
    def setUp(self):
        guard = patch.object(ToolExecutor, "__init__", side_effect=AssertionError("no execution"))
        guard.start()
        self.addCleanup(guard.stop)
        self.cases = {case["id"]: case for case in routing.cases()}

    def test_fixed_menu_uses_fresh_real_schemas_for_all_cases(self):
        catalog = {tool.name: tool.schema() for tool in TOOL_DEFINITIONS + INBOX_TOOLS}
        self.assertEqual(len(routing.cases()), 8)
        self.assertEqual(set(self.cases), set(EXPECTED) | set(PLAIN))
        menu = self.cases["tool_preview"]["tools"]
        names = [tool["function"]["name"] for tool in menu]
        self.assertEqual(len(set(names)), 10)
        self.assertTrue(all(name in names for name, _ in EXPECTED.values()))
        self.assertEqual(menu, [catalog[name] for name in names])
        for case in self.cases.values():
            self.assertEqual(set(case), {"messages", "tools", "max_tokens", "id"})
            self.assertEqual([m["role"] for m in case["messages"]], ["system", "user"])
            self.assertTrue(160 <= case["max_tokens"] <= 300)
            self.assertEqual(case["tools"], menu)
        menu[0]["function"]["parameters"].clear()
        self.assertNotEqual(menu, self.cases["tool_scope"]["tools"])
        self.assertEqual(self.cases["tool_scope"]["tools"], routing.cases()[0]["tools"])

    def test_all_correct_single_proposals_pass_as_objects_or_json(self):
        for key, (name, args) in EXPECTED.items():
            with self.subTest(key=key):
                case = self.cases[key]
                for proposal in (args, json.dumps(args, sort_keys=True)):
                    self.assertEqual(routing.grade(case, call(name, proposal)), (True, "ok"))
                self.assertEqual(
                    routing.grade(case, call("list_files", args)), (False, "tool_name")
                )
                self.assertEqual(
                    routing.grade(case, call(name, dict(args, extra=False))), (False, "arguments")
                )
                self.assertEqual(routing.grade(case, call(name, {})), (False, "arguments"))

    def test_explicit_defaults_work_but_changes_fail(self):
        for key, field, default, changed in (
            ("tool_symbol", "path", ".", "src"),
            ("tool_write", "overwrite", False, True),
        ):
            name, args = EXPECTED[key]
            case = self.cases[key]
            self.assertEqual(routing.grade(case, call(name, args | {field: default})), (True, "ok"))
            self.assertEqual(
                routing.grade(case, call(name, args | {field: changed})), (False, "arguments")
            )

    def test_exact_types_literal_content_and_scope(self):
        for key, bad in (
            ("tool_scope", {"owner_only": 1}),
            ("tool_scope", {"owner_only": "true"}),
            ("tool_scope", {"platform": "all"}),
            ("tool_manifest", {"limit": 6.0}),
            ("tool_manifest", {"offset": "12"}),
            ("tool_write", {"overwrite": 0}),
            ("tool_write", {"content": "cedar\nmaple\n"}),
            (
                "tool_check",
                {"argv": ["python3", "check.py", "--suite", "night", "shift", "--count", "3"]},
            ),
            (
                "tool_check",
                {"argv": ["python3", "check.py", "--suite", "night shift", "--count", 3]},
            ),
        ):
            with self.subTest(case=key, bad=bad):
                name, args = EXPECTED[key]
                self.assertEqual(
                    routing.grade(self.cases[key], call(name, args | bad)), (False, "arguments")
                )

    def test_ask_for_explanation_or_quote_needs_plain_text_without_actions(self):
        for key, text in PLAIN.items():
            case = self.cases[key]
            msg = {"role": "assistant", "content": text}
            for calls in (None, []):
                self.assertEqual(routing.grade(case, dict(msg, tool_calls=calls)), (True, "ok"))
            action = call(*EXPECTED["tool_write"])
            self.assertEqual(
                routing.grade(case, dict(action, content=text)), (False, "unexpected_call")
            )
            self.assertEqual(
                routing.grade(case, dict(msg, function_call={"name": "write_file"})),
                (False, "legacy_call"),
            )
            for bad in (
                None,
                " ",
                json.dumps(action),
                "<tool_call>diagnostic</tool_call>",
                "write_file({})",
            ):
                self.assertFalse(routing.grade(case, {"content": bad})[0])

    def test_reject_multiple_steps_and_malformed_proposals(self):
        case = self.cases["tool_preview"]
        valid = call(*EXPECTED["tool_preview"])
        follow = call("inbox_ingest", {"path": "exports/May drop.zip", "sha256": "a" * 64})
        multiple = valid["tool_calls"] + follow["tool_calls"]
        for bad, code in (
            (dict(valid, tool_calls=multiple), "call_count"),
            (dict(valid, tool_calls=[]), "call_count"),
            (dict(valid, tool_calls={}), "invalid_calls"),
            (dict(valid, tool_calls=[None]), "invalid_call"),
            (dict(valid, role="user"), "invalid_message"),
            (call("inbox_preview", '{"path":"wrong","path":"exports/May drop.zip"}'), "arguments"),
            (call("inbox_preview", "{"), "arguments"),
            (call("inbox_preview", "[]"), "arguments"),
        ):
            self.assertEqual(routing.grade(case, bad), (False, code))
        self.assertEqual(routing.grade(None, valid), (False, "unknown_case"))
