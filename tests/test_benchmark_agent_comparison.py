"""Synthetic, offline checks of the optional JARVIS team comparison."""

import importlib
import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    bench = importlib.import_module("benchmark_agent_comparison")

ID = "f" * 32
SECRET = "fixture-placeholder"
WORKERS = ["testpeer", "otherpeer"]
AGENTS = ("--agent", WORKERS[0], "--agent", WORKERS[1])
ANSWERS = {
    "reserve": '{"arguments":{"minutes":25,"notify":false,"start":"10:30"},"name":"reserve"}',
    "queue": '{"dry_run":true, "ids":[7,2]}',
    "trace": "[[1,3],[4],[1,3],[2,5]]",
    "repair": "[false,2,2,3]",
    "budget": '["C","D",9,5]',
    "owner": '["park","M2",2]',
    "build": '{"compiled":false,"evidence":"A5","tested":false,"revision":2}',
}


class AgentComparison(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(bench.client, "token", side_effect=AssertionError))
        self.posts = []
        self.request = self.enterContext(
            patch.object(bench.client, "request", side_effect=self.reply)
        )

    def reply(self, path, body=None, **kwargs):
        if path == "/run":
            self.posts.append(body)
            return {"id": ID}
        self.assertEqual(path, f"/job?id={ID}&wait=1")
        payload = self.posts[-1]
        peers = payload["agents"]
        case = next(
            case
            for case, (prompt, _) in bench.CASES.items()
            if payload["prompt"] == prompt + bench.SUFFIX
        )
        answer = ANSWERS[case]
        results = [dict(agent="local", planning=bool(peers), answer=SECRET if peers else answer)]
        if peers:
            # Simulate the second worker finishing first. Only the first is correct.
            for peer in reversed(peers):
                results.append(dict(agent=peer, answer=answer if peer == peers[0] else SECRET))
            if payload["lead_style"] == "fast":
                answer = "{}"
            results.append(dict(agent="synthesis", answer=answer))
        return dict(
            id=ID,
            status="done",
            answer=answer,
            results=results,
            laptop_check="used" if payload.get("lead_style") == "auto" else "skipped",
            stage=SECRET,
        )

    def cli(self, *args):
        stream = io.StringIO()
        with redirect_stdout(stream), redirect_stderr(stream):
            code = bench.main(list(args))
        raw = stream.getvalue()
        for value in (ID, SECRET, *WORKERS, *ANSWERS.values(), "10:30", "M2"):
            self.assertNotIn(value, raw)
        return code, [json.loads(line) for line in raw.splitlines()]

    def test_dry_by_default_and_invalid_arguments_never_reach_client(self):
        for args in [(), AGENTS, ("--mode", "solo")]:
            code, lines = self.cli(*args)
            self.assertEqual(code, 0)
            self.assertTrue(lines[0]["dry_run"])
            self.assertEqual(set(lines[0]["cases"]), ANSWERS.keys())
        for args in [
            (),
            ("--mode", "auto"),
            ("--mode", "solo", *AGENTS),
            ("--agent", "iphone"),
            ("--agent", "synthesis"),
            ("--agent", "auto"),
            ("--agent", "laptop"),
            ("--agent", "192.0.2.1"),
            ("--agent", WORKERS[0], *AGENTS),
            ("--deadline", "14401", *AGENTS),
            ("--mode", "openai", *AGENTS),
            ("--case", SECRET, *AGENTS),
            ("--mode", "solo", "--mode", "solo"),
        ]:
            with self.subTest(args=args):
                self.assertEqual(self.cli("--run", *args)[0], 2)
        self.request.assert_not_called()

    def test_exact_types_even_nested_and_no_extra_content(self):
        for name, answer in ANSWERS.items():
            self.assertTrue(bench.grade(name, "  " + answer + "\n"))
        for invalid in (
            None,
            ' { "ids":[7,2], "dry_run":1 }',
            '{"ids":[7.0,2],"dry_run":true}',
            '{"ids":[2,7],"dry_run":true}',
            '{"ids":[],"ids":[7,2],"dry_run":true}',
            '{"ids":[7,2],"dry_run":true,"x":0}',
            ANSWERS["queue"] + " explained",
            "[[[[[NaN]]]]]",
            "[" * 1800 + "]" * 1800,
            " " * 4096 + ANSWERS["queue"],
        ):
            self.assertFalse(bench.grade("queue", invalid))
        self.assertFalse(bench.grade("reserve", ANSWERS["reserve"].replace("false", "0")))
        self.assertFalse(bench.grade("reserve", ANSWERS["reserve"].replace("25", "25.0")))

    def test_comparison_same_cases_rotating_order_and_no_private_outputs(self):
        code, lines = self.cli("--run", *AGENTS, "--deadline", "240")
        self.assertEqual(code, 0)
        self.assertEqual(lines[0]["jobs"], len(ANSWERS) * 3)
        self.assertEqual(len(self.posts), len(ANSWERS) * 3)
        self.assertEqual(
            [r["mode"] for r in lines[1:7]], ["solo", "auto", "fast", "auto", "fast", "solo"]
        )
        for i in range(0, len(self.posts), 3):
            self.assertEqual(len({r["prompt"] for r in self.posts[i : i + 3]}), 1)
        for payload, row in zip(self.posts, lines[1:-3], strict=True):
            self.assertIs(payload["allow_tools"], False)
            self.assertEqual(payload["deadline_s"], 240)
            self.assertGreaterEqual(row["wall_s"], 0)
            if row["mode"] == "solo":
                self.assertEqual(payload["mode"], "solo")
                self.assertEqual(payload["agents"], [])
                self.assertNotIn("lead_style", payload)
                self.assertEqual(row["worker_exact"], [])
            else:
                self.assertEqual(payload["mode"], "lead")
                self.assertEqual(payload["lead_style"], row["mode"])
                self.assertEqual(payload["agents"], WORKERS)
                self.assertEqual(row["worker_exact"], [True, False])
                self.assertEqual(row["independent_check"], row["mode"] == "auto")
        solo, auto, fast = lines[-3:]
        self.assertEqual(solo["exact"], len(ANSWERS))
        self.assertEqual(auto["full_team_exact"], len(ANSWERS))
        self.assertEqual(auto["independent_checks"], len(ANSWERS))
        self.assertEqual(fast["independent_checks"], 0)
        self.assertEqual(fast["exact"], 0)
        self.assertEqual(fast["lost_correct_worker"], len(ANSWERS))

    def test_missing_failed_or_partial_workers_never_earn_team_credit(self):
        for event in ("missing", "error", "partial"):

            def broken(*args, **kwargs):
                result = self.reply(*args, **kwargs)
                rows = result.get("results")
                if rows:
                    if event == "missing":
                        rows.pop(2)
                    else:
                        rows[2][event] = True
                return result

            with self.subTest(event=event):
                self.request.side_effect = broken
                code, lines = self.cli("--run", *AGENTS, "--mode", "auto", "--case", "reserve")
                row, summary = lines[-2:]
                self.assertEqual(code, 0)
                self.assertEqual(row["worker_exact"], [None, False])
                self.assertEqual(summary["exact"], 1)
                self.assertEqual(summary["degraded"], 1)
                self.assertEqual(summary["full_team_exact"], 0)

    def test_filtered_worker_is_individually_graded_but_team_is_degraded(self):
        job = {
            "answer": ANSWERS["queue"],
            "lead_checks": {"usable": 1},
            "results": [
                {"agent": "local", "planning": True, "answer": "plan"},
                {"agent": WORKERS[0], "answer": "invalid"},
                {"agent": WORKERS[1], "answer": ANSWERS["queue"]},
                {"agent": "synthesis", "answer": ANSWERS["queue"]},
            ],
        }
        result = bench.score("queue", job, WORKERS)
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(result["worker_exact"], [False, True])
        self.assertTrue(result["exact"])
        self.assertFalse(result["lost_correct_worker"])

    def test_rejected_unknown_or_cancelled_tasks_stop_without_retry(self):
        for event in ("rejected", "bad_id", "timeout", "cancelled", "unexpected", "wrong_scope"):
            self.posts.clear()

            def broken(*args, **kwargs):
                result = self.reply(*args, **kwargs)
                if event == "rejected":
                    raise bench.client.ClientError(SECRET)
                if event == "bad_id":
                    result["id"] = SECRET
                if "results" in result:
                    if event == "cancelled":
                        result["status"] = "cancelled"
                    if event == "unexpected":
                        result["results"][0]["agent"] = "otherpeer"
                    if event == "wrong_scope":
                        result["requests"] = [SECRET]
                return result

            self.request.side_effect = broken
            with self.subTest(event=event):
                if event == "timeout":
                    with patch.object(bench.client, "execute", return_value=({}, 4)):
                        code, lines = self.cli("--run", "--mode", "solo")
                else:
                    code, lines = self.cli("--run", "--mode", "solo")
                self.assertEqual(code, 3)
                self.assertEqual(len(self.posts), 1)
                self.assertEqual(lines[-1]["attempted"], 1)
                self.assertEqual(lines[-1]["completed"], 0)
                self.assertEqual(lines[-1]["exact"], 0)
