"""Independent solutions and near misses, all run through the JARVIS sandbox."""

import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.sandbox import CommandSandbox
from jarvis.workspace import Workspace

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    bench = importlib.import_module("quality_coding_cases")


_GOOD = {
    "deps": """
def f(x):
    graph, roots = x
    need = set(roots)
    todo = list(roots)
    while todo:
        key = todo.pop()
        if key not in graph:
            return None
        todo.extend(set(graph[key]) - need)
        need.update(graph[key])
    result = []
    while need:
        ready = sorted(k for k in need if not need.intersection(graph[k]))
        if not ready:
            return None
        need.difference_update(ready)
        result.append(ready)
    return result
""",
    "cache": """
def f(x):
    size, events = x
    data, out = {}, []
    for time, key, *write in events:
        data = {k: v for k,v in data.items() if v[1] > time}
        old = data.pop(key, None)
        if write:
            value, ttl = write
            if ttl:
                data[key] = (value, time + ttl)
            if len(data) > size:
                del data[next(iter(data))]
        else:
            out.append(old[0] if old else None)
            if old:
                data[key] = old
    return out
""",
    "jobs": """
from functools import cache
def f(x):
    x.sort()
    @cache
    def plan(i):
        if i == len(x):
            return (0, [])
        _, end, reward, name = x[i]
        j = i + 1
        while j < len(x) and x[j][0] < end:
            j += 1
        score, ids = plan(j)
        return min(plan(i + 1), (reward + score, [name] + ids),
                   key=lambda p: (-p[0], len(p[1]), p[1]))
    return plan(0)
""",
    "changes": """
import json
def f(x):
    out = []
    def visit(a, b, path):
        if isinstance(a, dict) and isinstance(b, dict):
            for k in a.keys() | b.keys():
                sub = path + '/' + k.replace('~','~0').replace('/','~1')
                if k not in b:
                    out.append(['del', sub])
                elif k not in a:
                    out.append(['set', sub, b[k]])
                else:
                    visit(a[k], b[k], sub)
        elif json.dumps(a, sort_keys=True) != json.dumps(b, sort_keys=True):
            out.append(['set', path, b])
    visit(*x, '')
    return sorted(out, key=lambda row: row[1])
""",
    "terms": r"""
def f(x):
    quoted = escaped = False
    out, current = [], None
    for ch in x:
        if escaped:
            current[1] += ch
            escaped = False
        elif ch.isspace() and not quoted:
            current = None
        else:
            if current is None:
                current = [ch == '-', '']
                out.append(current)
                if current[0]:
                    continue
            if ch == '"':
                quoted = not quoted
            elif ch == '\\':
                escaped = True
            else:
                current[1] += ch
    return None if quoted or escaped else out
""",
    "peak": """
def f(x):
    times = sorted({t for _, s, e in x for t in (s, e)})
    best = 0
    spans = []
    for a, b in zip(times, times[1:]):
        count = len({user for user, s, e in x if s <= a < e})
        if count > best:
            best, spans = count, []
        if count and best == count:
            if spans and spans[-1][1] == a:
                spans[-1][1] = b
            else:
                spans.append([a, b])
    if not spans:
        return [0, None, None, 0]
    return [best, *spans[0], sum(b-a for a,b in spans)]
""",
}

# One plausible implementation error for each task.
_MISS = {
    "deps": ("need = set(roots)", "need = set(graph)"),
    "cache": ("v[1] > time", "v[1] >= time"),
    "jobs": ("x[j][0] < end", "x[j][0] <= end"),
    "changes": ("json.dumps(a, sort_keys=True) != json.dumps(b, sort_keys=True)", "a != b"),
    "terms": ("quoted or escaped", "quoted"),
    "peak": (
        "{user for user, s, e in x if s <= a < e}",
        "[user for user, s, e in x if s <= a < e]",
    ),
}


class QualityCodingTests(unittest.TestCase):
    def test_six_independent_requests(self):
        cases = bench.cases()
        self.assertEqual(len(cases), 6)
        self.assertEqual({c["id"] for c in cases}, set(_GOOD))
        self.assertEqual(bench.cases(), cases)
        for case in cases:
            self.assertEqual(set(case), {"id", "messages", "max_tokens"})
            self.assertTrue(400 <= case["max_tokens"] <= 800)
            self.assertEqual([msg["role"] for msg in case["messages"]], ["system", "user"])
            self.assertIn("f(x)", case["messages"][0]["content"])
        cases[0]["messages"][1]["content"] = "changed"
        self.assertNotEqual(cases, bench.cases())

    def test_valid_and_nearly_correct_answers_in_disposable_sandboxes(self):
        with tempfile.TemporaryDirectory() as tmp:
            ok, reason = CommandSandbox(Workspace(Path(tmp))).doctor()
        if not ok:
            self.skipTest(reason)
        for case in bench.cases():
            key = case["id"]
            with self.subTest(task=key):
                good = _GOOD[key]
                bad = good.replace(*_MISS[key])
                self.assertNotEqual(good, bad)
                fenced = {"role": "assistant", "content": "```python\n" + good + "\n```"}
                self.assertEqual(bench.grade(case, fenced), (True, "ok"))
                self.assertEqual(bench.grade(case, {"content": bad}), (False, "wrong"))

    def test_reject_empty_or_tool_replies_before_running_any_code(self):
        with patch.object(CommandSandbox, "run") as run:
            for response in (
                None,
                {},
                {"content": " "},
                {"content": []},
                {"content": "x" * 16001},
                {"content": "pass", "tool_calls": [{"name": "write_file"}]},
            ):
                self.assertFalse(bench.grade(bench.cases()[0], response)[0])
            run.assert_not_called()

    def test_unavailable_sandbox_never_falls_back(self):
        with (
            patch.object(CommandSandbox, "doctor", return_value=(False, "disabled")),
            patch.object(CommandSandbox, "run") as run,
        ):
            answer = bench.grade(bench.cases()[0], {"content": "raise RuntimeError"})
        self.assertEqual(answer, (False, "sandbox"))
        run.assert_not_called()

    def test_expected_outputs_stay_outside_snapshot_and_guarded_argv(self):
        paths = []

        def inspect(sandbox, argv, *, timeout, output_limit, expected_files):
            root = sandbox.workspace.root
            paths.append(root)
            self.assertEqual(argv, ["python3", "-I", "-S", "probe.py"])
            self.assertEqual(set(expected_files), {"inputs.json", "probe.py", "candidate.py"})
            self.assertEqual({p.name for p in root.iterdir()}, set(expected_files))
            self.assertEqual(json.loads((root / "inputs.json").read_text()), [3])
            for path in root.iterdir():
                self.assertNotIn("hidden", path.read_text())
            return {"returncode": 0, "stopped": None, "output": "untrusted error"}

        with (
            patch.dict(bench._TASKS, {"demo": (512, "noop", [(3, "hidden")])}),
            patch.object(CommandSandbox, "doctor", return_value=(True, "")),
            patch.object(CommandSandbox, "run", inspect),
        ):
            answer = bench.grade({"id": "demo"}, {"content": "def f(x): return x"})
        self.assertEqual(answer, (False, "output"))
        self.assertFalse(paths[0].exists())

    def test_stopped_or_crashed_candidates_never_pass(self):
        for stopped, exit_code, reason in (("timeout", 0, "stopped"), (None, 1, "runtime")):
            result = {"returncode": exit_code, "stopped": stopped, "output": "private"}
            with (
                patch.object(CommandSandbox, "doctor", return_value=(True, "")),
                patch.object(CommandSandbox, "run", return_value=result),
            ):
                verdict = bench.grade(bench.cases()[0], {"content": "pass"})
            self.assertEqual(verdict, (False, reason))
