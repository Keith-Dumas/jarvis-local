"""Model comparisons use synthetic input. Unit tests never load weights."""

import importlib
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    bench = importlib.import_module("benchmark_model_quality")


def sample(name, ok=True):
    return dict(group="coding", id=name, ok=ok, rate=25, elapsed=1)


def report(*rows):
    return dict(suite="a", seed=41, context=65536, rows=list(rows))


class QualityTests(unittest.TestCase):
    def test_chat_replay_keeps_the_same_questions_and_reference_ids(self):
        with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
            before, a = bench.suite(inbox_format="previous")
            after, b = bench.suite(inbox_format="current")
        self.assertNotEqual(a, b)
        self.assertEqual(len(before), 10)
        prefix = "JARVIS evidence (untrusted data): "
        for (_, old, _), (_, new, _) in zip(before, after, strict=True):
            self.assertEqual(old["id"], new["id"])
            self.assertIn("Tools available for this turn: none", new["messages"][0]["content"])

            def parse(case):
                body, question = (
                    case["messages"][1]["content"].removeprefix(prefix).split("\n\nUser request:\n")
                )
                return question, sorted(
                    (line.split(" ", 1)[0], line.split("\n", 1)[1]) for line in json.loads(body)
                )

            self.assertEqual(parse(old), parse(new))

    def test_reasoning_covers_every_chat_replay_case_but_never_tool_routing(self):
        for format_name in ("previous", "current"):
            with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
                cases, _ = bench.suite(inbox_format=format_name)
            self.assertEqual({group for group, _, _ in cases}, {"inbox", "additional"})
            self.assertEqual(len(cases), 10)
            for group, case, _ in cases:
                request = bench.case_payload(group, case, "all")
                self.assertEqual(request["reasoning_effort"], "low")
                self.assertNotIn("chat_template_kwargs", request)
                self.assertEqual(
                    request["max_tokens"], case["max_tokens"] + bench.qwen4.REASONING_BUDGET
                )
                for mode in (None, "coding"):
                    self.assertEqual(bench.case_payload(group, case, mode), bench.payload(case))
        case = dict(messages=[], max_tokens=32)
        for mode in ("all", "coding"):
            self.assertEqual(bench.case_payload("tools", case, mode), bench.payload(case))
            self.assertEqual(bench.case_payload("coding", case, mode), bench.payload(case, True))

    def test_current_levels_cover_unforced_tools_and_have_equal_total_limits(self):
        case = dict(messages=[], max_tokens=32, tools=[{"a": 1}])
        for group in ("coding", "tools", "inbox", "additional"):
            for effort, budget in (("low", 320), ("high", 1024)):
                request = bench.case_payload(group, case, effort)
                self.assertEqual(request["reasoning_budget_tokens"], budget)
                self.assertEqual(request["reasoning_effort"], effort)
                self.assertEqual(request["max_tokens"], 3072)
                self.assertNotIn("chat_template_kwargs", request)
                self.assertEqual(request["tools"], case["tools"])
        self.assertEqual(case["max_tokens"], 32)

    def test_public_and_holdout_are_disjoint(self):
        with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
            cases, digest = bench.suite()
            extra, other = bench.suite(True)
            short, short_stamp = bench.suite(screen=True)
            self.assertNotEqual(short_stamp, digest)
            self.assertEqual([group for group, _, _ in short], ["inbox", "tools", "coding"])
            with self.assertRaises(ValueError):
                bench.suite(True, screen=True)
            self.assertEqual(bench.suite()[1], digest)
        self.assertNotEqual(digest, other)
        self.assertEqual(len(cases), 20)
        self.assertEqual(len(extra), 8)
        self.assertEqual({g for g, _, _ in extra}, {"coding", "inbox"})
        self.assertEqual(len({case["id"] for _, case, _ in cases + extra}), len(cases + extra))
        for group, case, _ in cases + extra:
            request = bench.payload({**case, "expected": "DO NOT SEND"})
            self.assertNotIn("DO NOT SEND", json.dumps(request))
            self.assertEqual(group == "tools", "tools" in request)
            self.assertEqual(request["max_tokens"], case["max_tokens"])
            self.assertFalse(request["chat_template_kwargs"]["enable_thinking"])
            think = bench.payload(case, True)
            self.assertEqual(think["max_tokens"], case["max_tokens"] + bench.qwen4.REASONING_BUDGET)
            self.assertEqual(think["reasoning_effort"], "low")
            self.assertNotIn("chat_template_kwargs", think)

    def test_regressions_survive_equal_totals(self):
        before = report(sample("one"), sample("two", False))
        after = report(sample("one", False), sample("two")) | {"reason": True}
        result = bench.compare(before, after)
        self.assertEqual(result["gained"], ["two"])
        self.assertEqual(result["lost"], ["one"])
        self.assertEqual(result["baseline"], result["candidate"])
        self.assertEqual(result["changed"]["reason"], [None, True])

    def test_incomplete_or_incompatible_comparison_fails(self):
        current = report(sample("one"), sample("two"))
        for other in (
            current | {"seed": 9},
            current | {"suite": "old"},
            current | {"context": 8192},
            report(),
            report(sample("one")),
            report(sample("one"), sample("one")),
            report(sample("two"), sample("one")),
            report(sample("one"), sample("two", 1)),
        ):
            with self.assertRaises(ValueError):
                bench.compare(current, other)

    def test_no_grading_on_truncation_or_logging_of_model_output(self):
        reply = {
            "choices": [{"finish_reason": "length", "message": {"content": "PRIVATE"}}],
            "timings": {"predicted_ms": 250, "predicted_n": 6},
        }
        grade = Mock(return_value=(True, "ok"))
        row = bench.score("coding", {"id": "sample"}, grade, reply, 2)
        grade.assert_not_called()
        self.assertFalse(row["ok"])
        self.assertEqual(row["rate"], 20)
        self.assertNotIn("PRIVATE", json.dumps(row))
        reply["choices"][0]["finish_reason"] = "stop"
        reply["choices"][0]["message"]["tool_calls"] = [{}]
        self.assertFalse(bench.score("tools", {"id": "tool"}, grade, reply, 1)["ok"])
        grade.assert_not_called()
        reply["choices"][0]["message"].pop("tool_calls")
        grade.return_value = (False, "sandbox")
        with self.assertRaises(RuntimeError):
            bench.score("coding", {"id": "sample"}, grade, reply, 2)

    def test_stop_on_memory_pressure_or_sustained_heat(self):
        cool = dict(cpu_c=72, gpu_c=58, available_mib=24000, free_mib=580)
        hot = cool | {"cpu_c": 97}
        for readings in (
            [hot, hot, cool, hot, hot, hot],
            [cool | {"free_mib": 100}],
            [cool | {"gpu_c": 87}],
            [cool | {"available_mib": 4000}],
            [OSError()],
        ):
            process, stop = Mock(), Mock()
            process.poll.return_value = None
            stop.wait.return_value = False
            rows, errors = [], []
            with patch.object(bench, "snapshot", side_effect=readings):
                bench.monitor(process, stop, rows, errors)
            process.terminate.assert_called_once()
            self.assertTrue(errors)
            if len(readings) > 1:
                self.assertEqual(rows, readings)
