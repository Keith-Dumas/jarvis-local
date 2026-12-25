"""Exercise the holdout answer keys independently through the offline grader."""

import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.sandbox import CommandSandbox
from jarvis.workspace import Workspace

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    base = importlib.import_module("quality_coding_cases")
    holdout = importlib.import_module("quality_holdout_cases")


_GOOD = {
    "stream": r"""
def f(x):
    output = []
    chunks = ''.join(x).replace('\r\n', '\n').replace('\r', '\n')
    data = []
    for line in chunks.split('\n')[:-1]:
        if not line:
            if data:
                value = '\n'.join(data)
                if value == '[DONE]':
                    break
                output.append(value)
                data = []
        elif line.partition(':')[0] == 'data':
            data.append(line.partition(':')[2].removeprefix(' '))
    return output
""",
    "revisions": """
def f(x):
    latest = {}
    for account, thread, mid, rev, sent, text in x:
        key = account, thread, mid
        if key not in latest or rev >= latest[key][0]:
            latest[key] = rev, sent, text
    order = sorted(latest, key=lambda k: (latest[k][1], k))
    return [[*k, latest[k][2]] for k in order if latest[k][2] is not None]
""",
    "edits": """
def f(x):
    text, edits = x
    boundaries = {0: 0}
    offset = 0
    for i, ch in enumerate(text, 1):
        offset += len(ch.encode())
        boundaries[offset] = i
    pos, out = 0, []
    for a, b, value in sorted(edits, key=lambda e: (e[0], e[1])):
        if a not in boundaries or b not in boundaries or a < pos or b < a:
            return None
        out.extend((text[boundaries[pos]:boundaries[a]], value))
        pos = b
    return ''.join(out) + text[boundaries[pos]:]
""",
    "packing": """
from functools import cache
def f(x):
    budget, chunks = x
    groups = {}
    for i, (source, cost, score) in enumerate(chunks):
        groups.setdefault(source, []).append((cost, score, i))
    options = list(groups.values())
    @cache
    def plan(j, n):
        if j == len(options):
            return 0, 0, []
        best = plan(j+1, n)
        for cost, score, i in options[j]:
            if cost <= n:
                loss, spent, ids = plan(j+1, n-cost)
                best = min(best, (loss-score, spent+cost, sorted(ids+[i])))
        return best
    return plan(0, budget)[2]
""",
}

_MISS = {
    "stream": (".removeprefix(' ')", ".strip()"),
    "revisions": ("rev >= latest", "rev > latest"),
    "edits": ("(e[0], e[1])", "e[0]"),
    "packing": ("sorted(ids+[i])", "[i]+ids"),
}


class QualityHoldoutCasesTests(unittest.TestCase):
    def test_four_new_short_prompts_and_same_sandbox(self):
        cases = holdout.cases()
        self.assertEqual(cases, holdout.cases())
        self.assertEqual(len(cases), 4)
        self.assertEqual({c["id"] for c in cases}, set(_GOOD))
        self.assertTrue(set(_GOOD).isdisjoint(c["id"] for c in base.cases()))
        self.assertIs(holdout.grade_submission, base.grade_submission)
        for case in cases:
            self.assertEqual(set(case), {"id", "messages", "max_tokens"})
            self.assertTrue(400 <= case["max_tokens"] <= 600)
            self.assertEqual([msg["role"] for msg in case["messages"]], ["system", "user"])
            self.assertIn("f(x)", case["messages"][0]["content"])

    def test_reference_and_near_miss_per_holdout(self):
        with tempfile.TemporaryDirectory() as temp:
            ready, reason = CommandSandbox(Workspace(Path(temp))).doctor()
        if not ready:
            self.skipTest(reason)
        for case in holdout.cases():
            key = case["id"]
            with self.subTest(task=key):
                good = _GOOD[key]
                bad = good.replace(*_MISS[key])
                self.assertNotEqual(good, bad)
                self.assertEqual(holdout.grade(case, {"content": good}), (True, "ok"))
                self.assertEqual(holdout.grade(case, {"content": bad}), (False, "wrong"))

    def test_no_unsandboxed_fallback(self):
        with (
            patch.object(CommandSandbox, "doctor", return_value=(False, "blocked")),
            patch.object(CommandSandbox, "run") as run,
        ):
            for case in holdout.cases():
                message = {"content": _GOOD[case["id"]]}
                self.assertEqual(holdout.grade(case, message), (False, "sandbox"))
            run.assert_not_called()
