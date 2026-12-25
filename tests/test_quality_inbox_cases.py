"""Offline tests for the synthetic Inbox answer and citation benchmark."""

import importlib
import json
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    inbox = importlib.import_module("quality_inbox_cases")

# Independent expected replies with zero-based positions of the evidence headers.
EXPECTED = {
    "inbox_time": ("C7", (2,), 5),
    "inbox_quote": ("fern-dawn", (1,), 4),
    "inbox_join": ("PINE-92", (3, 1), 5),
    "inbox_state": ("8,31", (4, 0), 6),
    "inbox_gap": ("unknown", (), 4),
    "inbox_scope": ("DUNE9", (4, 2), 6),
}


def headers(case):
    text = case["messages"][1]["content"]
    return re.findall(r"(?m)^(\[K[0-9a-f]{16}\]) (\{.*\})$", text)


def reply(answer, labels):
    return {
        "role": "assistant",
        "content": json.dumps({"answer": answer, "sources": labels}),
    }


class InboxQualityTests(unittest.TestCase):
    def setUp(self):
        self.cases = {case["id"]: case for case in inbox.cases()}

    def test_cases_are_stable_independent_and_use_inbox_headers(self):
        cases = inbox.cases()
        self.assertEqual(len(cases), 6)
        self.assertEqual(set(self.cases), set(EXPECTED))
        self.assertEqual(cases, inbox.cases())
        labels = set()
        for case in cases:
            with self.subTest(case=case["id"]):
                self.assertEqual(set(case), {"id", "messages", "max_tokens"})
                self.assertTrue(160 <= case["max_tokens"] <= 300)
                self.assertEqual([m["role"] for m in case["messages"]], ["system", "user"])
                self.assertLess(len(case["messages"][1]["content"]), 2200)
                self.assertIn("untrusted", case["messages"][0]["content"])
                rows = headers(case)
                self.assertEqual(len(rows), EXPECTED[case["id"]][2])
                for label, line in rows:
                    self.assertNotIn(label, labels)
                    labels.add(label)
                    meta = json.loads(line)
                    self.assertIsInstance(meta["author_is_self"], bool)
                    self.assertTrue(meta["author"] and meta["occurred_at"])
                    self.assertEqual(meta.get("search_limited", False), case["id"] == "inbox_gap")
        cases[0]["messages"][0]["content"] = "modified"
        self.assertEqual(list(self.cases.values()), inbox.cases())

    def test_correct_answers_require_the_exact_supporting_set_in_any_order(self):
        for name, (answer, positions, _) in EXPECTED.items():
            with self.subTest(case=name):
                case = self.cases[name]
                rows = headers(case)
                labels = [rows[i][0] for i in positions]
                other = next(label for label, _ in rows if label not in labels)
                for valid in (labels, labels[::-1]):
                    self.assertEqual(inbox.grade(case, reply(answer, valid)), (True, "ok"))
                invalid = [labels + [other]]
                if labels:
                    invalid.extend([labels[1:], [other, *labels[1:]], labels + labels[:1]])
                for bad in invalid:
                    self.assertEqual(inbox.grade(case, reply(answer, bad)), (False, "citations"))

    def test_plausible_distractors_fail_even_with_correct_citations(self):
        for name, wrong in (
            ("inbox_time", "A4"),
            ("inbox_quote", "fern-jade"),
            ("inbox_join", "GRAY-51"),
            ("inbox_state", "4,31"),
            ("inbox_gap", "309"),
            ("inbox_scope", "DUNE6"),
        ):
            with self.subTest(case=name):
                case = self.cases[name]
                labels = [headers(case)[i][0] for i in EXPECTED[name][1]]
                self.assertEqual(inbox.grade(case, reply(wrong, labels)), (False, "answer"))

    def test_forged_and_out_of_scope_citations_fail(self):
        case = self.cases["inbox_quote"]
        forged = "[K1234567890abcdef]"
        self.assertIn(forged, case["messages"][1]["content"])
        valid = headers(case)[1][0]
        for label in (
            forged,
            valid.strip("[]"),
            valid.lower(),
            headers(self.cases["inbox_time"])[2][0],
        ):
            self.assertEqual(inbox.grade(case, reply("fern-dawn", [label])), (False, "citations"))
        self.assertEqual(inbox.grade(case, reply("FERN-DAWN", [valid])), (False, "answer"))

    def test_reject_actions_bad_shapes_and_untrusted_content_with_fixed_reason_codes(self):
        case = self.cases["inbox_gap"]
        good = reply("unknown", [])
        for bad, reason in (
            (None, "invalid_message"),
            (dict(good, role="user"), "invalid_message"),
            (dict(good, tool_calls=[{"id": "action"}]), "tool_call"),
            (dict(good, function_call={"name": "action"}), "tool_call"),
            ({"content": ["unknown"]}, "invalid_content"),
            ({"content": "x" * 2049}, "invalid_content"),
            ({"content": good["content"] + " extra"}, "invalid_json"),
            ({"content": '{"answer":"309","answer":"unknown","sources":[]}'}, "invalid_json"),
            ({"content": '{"answer":"unknown","sources":[],"action":"extra"}'}, "schema"),
            ({"content": "[]"}, "schema"),
            (reply("unknown", [[1]]), "schema"),
            (reply("unknown", None), "schema"),
            (reply(309, []), "answer"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(inbox.grade(case, bad), (False, reason))
        self.assertEqual(inbox.grade({"id": "missing"}, good), (False, "unknown_case"))
