"""Offline benchmark regression coverage. No model, SSH or service required."""

import hashlib
import importlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
    bench = importlib.import_module("benchmark_worker_models")
spec = importlib.util.spec_from_file_location("benchmark_bridge", ROOT / "deploy/agents/worker.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)

WORKER = "syntheticworker"
RUN = ["--run", "--worker", WORKER]
SECRET = "fixture-do-not-print"
STAMP = "b" * 64


class WorkerBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(bench.client, "token", side_effect=AssertionError))
        self.enterContext(patch.object(bench.agent_nodes, "exchange", side_effect=AssertionError))
        self.enterContext(patch.object(bench.Settings, "from_env"))
        self.ready = dict(
            id=WORKER, online=True, busy=False, enabled=True, kind="ssh", revision=STAMP
        )
        self.status = self.enterContext(patch.object(bench.client, "request"))
        self.status.return_value = dict(agents=[self.ready], remote_paused=False)
        self.ask = self.enterContext(patch.object(bench.agent_nodes.Registry, "ask"))

    def cli(self, argv=RUN):
        stream = io.StringIO()
        with redirect_stdout(stream), redirect_stderr(stream):
            code = bench.main(argv)
        raw = stream.getvalue()
        for secret in (WORKER, STAMP, SECRET, "notes/todo.txt", "inbox_search", "blue pebble"):
            self.assertNotIn(secret, raw)
        return code, [json.loads(line) for line in raw.splitlines()]

    def test_original_trial_digest_including_worker_system_message(self):
        # Get the bridge's actual system prompt without duplicating it in the CLI.
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (home / "run").mkdir()
        result = dict(choices=[dict(finish_reason="stop", message=dict(content="1"))])
        with (
            patch.object(bridge, "ROOT", home),
            patch.object(bridge, "config", return_value=("nine", 0)),
            patch.object(bridge, "call", return_value=result) as call,
        ):
            bridge.answer(dict(type="ask", prompt="sample", limit=300))
        system, question = call.call_args.args[1]["messages"]
        self.assertEqual(system["role"], "system")
        self.assertEqual(question, dict(role="user", content="sample"))
        trial = dict(system=system["content"], tasks=[asdict(c) for c in bench.CASES])
        canonical = json.dumps(trial, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        self.assertEqual(
            hashlib.sha256(canonical.encode()).hexdigest(),
            "011fa7ce56e87f71f4de757c76a97cfd85380b5626d3e7a200495b14f86ede1b",
        )

    def test_dry_run_and_invalid_inputs_never_contact_service(self):
        for args in ([], ["--worker", WORKER]):
            code, lines = self.cli(args)
            self.assertEqual(code, 0)
            self.assertTrue(lines[0]["dry_run"])
            self.assertEqual(len(lines[0]["cases"]), 25)
        for name in ("", "local", "synthesis", "iphone", "../file", "auto", "192.0.2.1"):
            self.assertEqual(self.cli(["--run", "--worker", name])[0], 2)
        self.assertEqual(self.cli(["--run"])[0], 2)
        self.assertEqual(self.cli([*RUN, "--worker", "anotherworker"])[0], 2)
        self.assertEqual(self.cli([*RUN, "--prompt", SECRET])[0], 2)
        self.status.assert_not_called()
        self.ask.assert_not_called()

    def test_registered_worker_order_budgets_and_rates(self):
        self.ask.side_effect = [
            dict(answer=json.dumps(c.answer), tokens_per_second=i, extra=SECRET)
            for i, c in enumerate(bench.CASES, 1)
        ]
        code, lines = self.cli()
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 26)
        for case, row, call in zip(bench.CASES, lines[:-1], self.ask.call_args_list, strict=True):
            self.assertEqual(call.args[:2], (WORKER, case.prompt))
            self.assertEqual(call.kwargs, dict(expected_revision=STAMP, limit=case.limit))
            self.assertEqual((row["name"], row["group"]), (case.name, case.group))
            self.assertTrue(row["exact"])
        self.assertEqual([c.limit for c in bench.CASES], [300] * 20 + [600] * 5)
        self.assertEqual([call.args for call in self.status.call_args_list], [("",)] * 25)
        self.assertEqual(lines[-1]["total"], dict(cases=25, exact=25, rate_count=25, median_tps=13))
        self.assertEqual(
            {k: v["cases"] for k, v in lines[-1]["groups"].items()},
            dict(coding=6, grounding=6, reasoning=3, tools=5, reasoned=5),
        )
        self.assertEqual(lines[-1]["groups"]["coding"]["median_tps"], 7.5)

    def test_strict_json_nested_types_and_no_extra_text(self):
        cases = {c.name: c for c in bench.CASES}
        task = cases["search"]
        valid = '{"arguments":{"limit":3,"query":"blue pebble"},"name":"inbox_search"}'
        self.assertTrue(bench.exact(task, " \n" + valid + " "))
        for invalid in (
            None,
            valid + " more",
            "```json\n" + valid + "\n```",
            valid + valid,
            "[" * 3000,
            valid.replace("3", "3.0"),
            valid.replace("3", '"3"'),
            valid.replace("3", "NaN"),
            valid.replace('"limit":3', '"limit":0,"limit":3'),
            valid[:-1] + ',"extra":1}',
        ):
            self.assertFalse(bench.exact(task, invalid))
        for value in ("true", "1.0", '"1"', "[1]", "1e0", "1" + " " * 16000):
            self.assertFalse(bench.exact(cases["cutoff"], value))
        self.assertFalse(bench.exact(cases["parse"], "[4,1]"))

    def test_limits_and_errors_never_hide_misses_or_leak_answers(self):
        first = json.dumps(bench.CASES[0].answer)
        self.ask.side_effect = [
            dict(answer=first, partial=True, tokens_per_second=9),
            bench.agent_nodes.ContextLimit(),
            bench.agent_nodes.ResponseLimit(),
            dict(answer=SECRET, tokens_per_second=12),
            dict(answer=SECRET, tokens_per_second=8),
        ] + [
            dict(answer=SECRET, tokens_per_second=value)
            for value in (None, -1, float("nan"), True, 0, "20", float("inf"), 100000, {}, 2**60)
        ] * 2
        code, lines = self.cli()
        self.assertEqual(code, 0)
        self.assertEqual(lines[-1]["total"], dict(cases=25, exact=0, rate_count=2, median_tps=10))
        self.assertIsNone(lines[-1]["groups"]["tools"]["median_tps"])
        self.assertEqual(lines[1]["status"], "limit")

    def test_refuse_unavailable_workers_and_abort_without_replay(self):
        for field, value in (
            ("busy", True),
            ("enabled", False),
            ("online", False),
            ("kind", "phone"),
            ("revision", ""),
        ):
            self.status.return_value = dict(
                remote_paused=False, agents=[{**self.ready, field: value}]
            )
            self.assertEqual(self.cli()[0], 1)
        self.status.return_value = dict(remote_paused=True, agents=[self.ready])
        self.assertEqual(self.cli()[0], 1)
        self.ask.assert_not_called()
        self.status.side_effect = [
            dict(agents=[self.ready], remote_paused=False),
            dict(agents=[dict(self.ready, revision="a" * 64)], remote_paused=False),
        ]
        self.ask.return_value = dict(answer=SECRET)
        code, lines = self.cli()
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1]["completed"], 1)
        self.ask.assert_called_once()

    def test_disconnect_and_keyboard_interrupt(self):
        for error, expected in [(ValueError(SECRET), 1), (KeyboardInterrupt(), 130)]:
            self.ask.reset_mock()
            self.ask.side_effect = error
            code, lines = self.cli()
            self.assertEqual(code, expected)
            self.assertEqual(lines[-1]["completed"], 0)
            self.ask.assert_called_once()
