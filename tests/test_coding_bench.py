"""Offline coding challenge checks with fixed fixtures and fake model streams."""

import importlib
import io
import json
import sys
import unittest
from contextlib import nullcontext, redirect_stdout
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    bench = importlib.import_module("verify_coding_bench")


def response(first, second):
    function = {"name": "submit_patch", "arguments": {"first": first, "second": second}}
    yield {"message": {"content": "ignored output"}, "done": False}
    yield {
        "message": {"tool_calls": [{"function": function}]},
        "done": True,
        "timings": {"predicted_n": 12, "predicted_ms": 500, "prompt_n": 55, "prompt_ms": 125},
    }


class CodingBenchTests(unittest.TestCase):
    def test_each_puzzle_has_one_pass_and_every_distractor_fails(self):
        expected = [((0, 2), 7), ((2, 1), 324), ((1, 0), 64)]
        for (check, code), (answer, total) in zip(bench.TASKS, expected, strict=True):
            for slot in ("first", "second"):
                for letter in bench.LABELS:
                    self.assertIn(f"{slot} {letter}:", code)
            for patch_id in product(range(3), repeat=2):
                with self.subTest(task=check.__name__, patch=patch_id):
                    actual = list(check(*patch_id))
                    self.assertEqual(len(actual), total)
                    self.assertEqual(all(actual), patch_id == answer)

    def test_invalid_or_multiple_calls_cannot_select_a_fixture(self):
        fn = {"name": "submit_patch", "arguments": {"first": "A", "second": "B"}}
        data = {"function": fn}
        for calls in (
            [],
            [data, data],
            [None],
            [{}],
            [{"function": {"name": "other"}}],
            [{"function": dict(fn, name="other")}],
            [{"function": dict(fn, arguments=dict(fn["arguments"], extra=True))}],
        ):
            self.assertIsNone(bench.selection({"tool_calls": calls}))
        turn = Mock()
        turn.chat_stream.return_value = response("A", "B; DROP TABLE scores")
        with patch.object(bench.sqlite3, "connect", side_effect=AssertionError):
            result = bench.measure(turn, bench.pagination, "synthetic")
        self.assertFalse(result["valid_call"])
        self.assertFalse(result["passed"])
        self.assertEqual(result["checks_run"], 0)
        self.assertNotIn("DROP TABLE", json.dumps(result))

    def test_unfinished_stream_does_not_run_checks(self):
        turn = Mock()
        turn.chat_stream.return_value = iter([{"done": False}])
        with self.assertRaisesRegex(RuntimeError, "Incomplete"):
            bench.measure(turn, Mock(side_effect=AssertionError), "synthetic")

    def simulate(self, compute, last):
        settings = SimpleNamespace(database="fixture")
        turn = Mock(compute=compute, window=32768)
        turn.chat_stream.side_effect = [response("A", "C"), response("C", "B"), response(*last)]
        output = io.StringIO()
        with (
            patch.object(bench, "idle_only", return_value=nullcontext()) as idle,
            patch.object(bench.qwen4, "ModelTurn", return_value=nullcontext(turn)) as model,
            redirect_stdout(output),
        ):
            passed = bench.benchmark("local", settings)
        idle.assert_called_once_with(settings.database)
        self.assertEqual(model.call_args.kwargs["response_tokens"], 1024)
        self.assertEqual(model.call_args.kwargs["context"], 32768)
        self.assertNotIn("worker_settings", vars(turn))
        self.assertEqual(model.call_args.kwargs["model"], bench.qwen4.ABLITERATED_MODEL)
        for call in turn.chat_stream.call_args_list:
            self.assertEqual(call.kwargs, dict(tools=[bench.SUBMIT], required_tool="submit_patch"))
            self.assertEqual(len(call.args[0]), 1)
        self.assertNotIn("ignored output", output.getvalue())
        return passed, [json.loads(line) for line in output.getvalue().splitlines()]

    def test_success_and_generation_metrics(self):
        passed, rows = self.simulate("local", "BA")
        self.assertTrue(passed)
        self.assertEqual(rows[0]["compute"], "local")
        self.assertEqual(rows[0]["format"], "tool")
        self.assertEqual(rows[-1]["tasks_passed"], 3)
        self.assertEqual(rows[-1]["valid_calls"], 3)
        self.assertEqual(rows[1]["tokens_per_second"], 22)
        self.assertEqual(rows[2]["prompt_tokens"], 55)
        self.assertEqual(rows[3]["generated_tokens"], 12)

    def test_valid_tool_call_can_be_a_wrong_repair(self):
        passed, rows = self.simulate("local", "AA")
        self.assertFalse(passed)
        self.assertEqual(rows[-1]["tasks_passed"], 2)
        self.assertEqual(rows[-1]["valid_calls"], 3)
        self.assertLess(rows[3]["checks_passed"], rows[3]["checks_run"])

    def test_refuses_to_score_unintended_fallback(self):
        with self.assertRaisesRegex(RuntimeError, "Unexpected compute mode"):
            self.simulate("shared", "BA")

    def test_retired_shared_profile_cannot_load_or_dispatch(self):
        with (
            patch.object(bench, "Registry", side_effect=AssertionError),
            patch.object(bench, "idle_only", side_effect=AssertionError),
            self.assertRaisesRegex(ValueError, "explicit --worker"),
        ):
            bench.benchmark("coder", SimpleNamespace())

    def test_worker_and_text_mode_score_the_same_fixed_tasks_independently(self):
        settings = SimpleNamespace(database="fixture")
        turn = Mock(compute="local", window=bench.CONTEXT)
        answers = ("AC", "CB", "BA")
        turn.chat_stream.side_effect = [
            iter(
                [
                    {"message": {"content": pair[0]}, "done": False},
                    {"message": {"content": pair[1]}, "done": True},
                ]
            )
            for pair in answers
        ]
        local, remote = io.StringIO(), io.StringIO()
        with (
            patch.object(bench, "idle_only", return_value=nullcontext()),
            patch.object(bench.qwen4, "ModelTurn", return_value=nullcontext(turn)),
            redirect_stdout(local),
        ):
            self.assertTrue(bench.benchmark("local-text", settings))
        with (
            patch.object(bench, "Registry") as make_registry,
            patch.object(bench, "idle_only", side_effect=AssertionError),
            patch.object(bench.qwen4, "ModelTurn", side_effect=AssertionError),
            redirect_stdout(remote),
        ):
            registry = make_registry.return_value
            registry.registrations.return_value = [{"id": "other"}, {"id": "helper"}]
            registry.probe.return_value = dict(online=True, model="sample", capabilities=["coding"])
            registry.ask.side_effect = [
                dict(answer=pair, tokens_per_second=20.5, request_bytes=830, response_bytes=172)
                for pair in answers
            ]
            self.assertTrue(bench.worker_benchmark("helper", settings))
            registry.probe.assert_called_once_with({"id": "helper"}, fresh=True)
        for workstation, worker in zip(
            turn.chat_stream.call_args_list, registry.ask.call_args_list, strict=True
        ):
            self.assertFalse(workstation.kwargs)
            self.assertEqual(worker.args[:2], ("helper", workstation.args[0][0]["content"]))
            self.assertEqual(worker.kwargs, {"limit": 1024})
        for output in (local, remote):
            rows = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual(rows[0]["format"], "text")
            self.assertEqual(rows[-1]["valid_calls"], 0)
            self.assertEqual(rows[-1]["valid_formats"], 3)
            self.assertEqual(rows[-1]["tasks_passed"], 3)
            self.assertEqual(rows[-1]["checks_passed"], 395)
            self.assertNotIn("answer", rows[1])
        self.assertEqual(rows[0]["compute"], "worker")
        self.assertEqual(rows[1]["tokens_per_second"], 20.5)
        self.assertEqual(rows[1]["request_bytes"], 830)
        self.assertEqual(rows[1]["response_bytes"], 172)

    def test_bad_text_format_does_not_grade_or_execute_untrusted_content(self):
        for answer in ("AC; SQL", "AB AB", "aC", "ＣＡ", "A", "ABC", "[A,C]", ""):
            with self.subTest(answer=answer):
                self.assertIsNone(bench.text_selection(answer))
        with patch.object(bench.sqlite3, "connect", side_effect=AssertionError):
            turn = Mock()
            turn.chat_stream.return_value = iter(
                [{"message": {"content": "AC; SQL"}, "done": True}]
            )
            row = bench.measure(turn, bench.pagination, "synthetic", text=True)
            self.assertEqual(row["checks_run"], 0)
            self.assertFalse(row["valid_format"])
            self.assertNotIn("SQL", json.dumps(row))
            turn.chat_stream.return_value = response("A", "C")
            with self.assertRaisesRegex(RuntimeError, "Unexpected tool"):
                bench.measure(turn, bench.pagination, "synthetic", text=True)

    def test_unavailable_worker_does_not_fall_back_or_replay(self):
        with (
            patch.object(bench, "Registry") as make_registry,
            patch.object(bench.qwen4, "ModelTurn", side_effect=AssertionError),
            redirect_stdout(io.StringIO()),
        ):
            registry = make_registry.return_value
            registry.registrations.return_value = [{"id": "peer"}]
            with self.assertRaises(ValueError):
                bench.worker_benchmark("unknown", SimpleNamespace())
            registry.probe.assert_not_called()
            for health in (dict(online=False), dict(online=True, capabilities=["text"])):
                registry.probe.return_value = health
                with self.assertRaises(ValueError):
                    bench.worker_benchmark("peer", SimpleNamespace())
            registry.ask.assert_not_called()
            registry.probe.return_value = dict(online=True, model="sample", capabilities=["coding"])
            registry.ask.side_effect = ValueError("Worker disconnected")
            with self.assertRaisesRegex(ValueError, "Worker disconnected"):
                bench.worker_benchmark("peer", SimpleNamespace())
            registry.ask.assert_called_once()
