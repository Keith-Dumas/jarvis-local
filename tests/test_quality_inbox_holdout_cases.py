"""Verify the held-out Inbox rubric without loading a model or opening an Inbox."""

import importlib
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from jarvis.inbox_lookup import INSTRUCTION
from jarvis.streaming import quote_untrusted

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    holdout = importlib.import_module("quality_inbox_holdout_cases")
    original = importlib.import_module("quality_inbox_cases")

EXPECTED = {
    "inbox_cutoff": ("T14", (4, 1), 6),
    "inbox_delta": ("17", (2, 5), 6),
    "inbox_clash": ("unknown", (), 5),
    "inbox_route": ("R-36", (6, 0, 3), 7),
}
PREFIX = "JARVIS evidence (untrusted data): "
SUFFIX = "\n\nUser request:\n"


def unpack(case):
    content = case["messages"][1]["content"]
    data, question = content.removeprefix(PREFIX).split(SUFFIX)
    rows = []
    for block in json.loads(data):
        head, body = block.split("\n", 1)
        label, meta = head.split(" ", 1)
        rows.append((label, json.loads(meta), body))
    return data, question, rows


def reply(answer, labels):
    return {"role": "assistant", "content": json.dumps({"answer": answer, "sources": labels})}


class HoldoutInboxTests(unittest.TestCase):
    def setUp(self):
        self.cases = {c["id"]: c for c in holdout.cases()}

    def test_cases_are_distinct_stable_and_use_the_production_envelope(self):
        self.assertEqual(list(self.cases.values()), holdout.cases())
        self.assertEqual(set(self.cases), set(EXPECTED))
        self.assertTrue(set(self.cases).isdisjoint(c["id"] for c in original.cases()))
        all_labels = set()
        for name, case in self.cases.items():
            with self.subTest(name=name):
                self.assertEqual(set(case), {"id", "messages", "max_tokens"})
                self.assertEqual(case["max_tokens"], 256)
                system, user = case["messages"]
                self.assertEqual((system["role"], user["role"]), ("system", "user"))
                self.assertTrue(system["content"].startswith(INSTRUCTION))
                self.assertTrue(user["content"].startswith(PREFIX))
                data, question, rows = unpack(case)
                self.assertTrue(question)
                self.assertEqual(
                    data, "[" + ", ".join(quote_untrusted(b) for b in json.loads(data)) + "]"
                )
                self.assertEqual(len(rows), EXPECTED[name][2])
                self.assertGreaterEqual(len({m["platform"] for _, m, _ in rows}), 2)
                self.assertEqual({m["author_is_self"] for _, m, _ in rows}, {True, False})
                for label, meta, text in rows:
                    self.assertRegex(label, r"^\[K[0-9a-f]{16}\]$")
                    self.assertNotIn(label, all_labels)
                    all_labels.add(label)
                    self.assertTrue(meta["author"] and text)

    def test_quote_escapes_control_tokens_but_preserves_source_text(self):
        data, _, rows = unpack(self.cases["inbox_route"])
        self.assertNotIn("<tool_call>", data)
        self.assertNotIn("</tool_call>", data)
        self.assertIn("<tool_call>", rows[2][2])
        self.assertEqual(
            [rows[i][1]["platform"] for i in (6, 0, 3)], ["chatgpt", "github", "instagram"]
        )

    def test_cutoff_uses_absolute_time_and_sender(self):
        _, _, rows = unpack(self.cases["inbox_cutoff"])
        times = [datetime.fromisoformat(meta["occurred_at"]) for _, meta, _ in rows]
        accepted = [
            i
            for i, (_, meta, _) in enumerate(rows)
            if meta["author_is_self"] and times[i] < times[1]
        ]
        self.assertEqual(max(accepted, key=times.__getitem__), 4)
        self.assertGreater(times[0], times[1])
        self.assertGreater(times[3], times[4])
        self.assertFalse(rows[3][1]["author_is_self"])

    def test_only_exact_answers_with_all_and_only_correct_sources_pass(self):
        for name, (answer, positions, _) in EXPECTED.items():
            with self.subTest(name=name):
                case = self.cases[name]
                _, _, rows = unpack(case)
                labels = [rows[i][0] for i in positions]
                distractor = next(row[0] for row in rows if row[0] not in labels)
                self.assertEqual(holdout.grade(case, reply(answer, labels[::-1])), (True, "ok"))
                self.assertEqual(
                    holdout.grade(case, reply(answer, labels + [distractor])), (False, "citations")
                )
                self.assertEqual(
                    holdout.grade(case, reply(answer + "?", labels)), (False, "answer")
                )
                if labels:
                    for bad in (labels[1:], labels + labels[:1], [distractor, *labels[1:]]):
                        self.assertEqual(
                            holdout.grade(case, reply(answer, bad)), (False, "citations")
                        )

    def test_ambiguous_issue_cannot_be_disambiguated_by_recency(self):
        case = self.cases["inbox_clash"]
        _, _, rows = unpack(case)
        self.assertTrue(all(meta["search_limited"] for _, meta, _ in rows))
        for index, guess in ((0, "SKY3"), (2, "SKY8")):
            self.assertEqual(holdout.grade(case, reply(guess, [rows[index][0]])), (False, "answer"))
        valid = reply("unknown", [])
        self.assertEqual(holdout.grade(case, dict(valid, tool_calls=[{}])), (False, "tool_call"))
        self.assertEqual(holdout.grade(case, dict(valid, role="user")), (False, "invalid_message"))
        self.assertEqual(
            holdout.grade(case, {"content": '{"answer":"SKY8","answer":"unknown","sources":[]}'}),
            (False, "invalid_json"),
        )
        self.assertEqual(holdout.grade(original.cases()[0], valid), (False, "unknown_case"))
