"""Offline tests. The scoped client receives only synthetic, in-memory responses."""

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
    bench = importlib.import_module("benchmark_agents")

TASK_ANSWERS = ["AC", "CB", "BA", "1", "13", "14"]
FIXTURE_ANSWERS = [
    ["B", 1, 2, 5, 1],
    [20, 48, "R3"],
    ["C2", "B", 2, 3],
    ["M1", "M4", "UNKNOWN"],
    ["C", 9, 9, 4, 7],
    [1, "E3", "failed"],
]
PRIVATE = "private-placeholder-inside-response"
WORKER = "testpeer"
ID = "b" * 32


class TeamBenchmark(unittest.TestCase):
    def setUp(self):
        # Fail rather than ever contacting a human's installation.
        self.enterContext(patch.object(bench.client, "token", side_effect=AssertionError))
        self.submissions = []
        self.request = self.enterContext(
            patch.object(bench.client, "request", side_effect=self.reply)
        )

    def reply(self, path, body=None, **kwargs):
        if path == "/run":
            self.submissions.append(body)
            return dict(id=ID)
        self.assertIn(path, ["/job?id=" + ID, "/job?id=" + ID + "&wait=1"])
        body = self.submissions[-1]
        roles = {"solo": ["local"], "delegate": [WORKER]}.get(
            body["mode"], [WORKER, "local", "synthesis"]
        )
        answers = dict(
            zip((t.prompt for t in bench.CODING + bench.LOGIC), TASK_ANSWERS, strict=True)
        )
        answers[bench.PROMPT] = json.dumps(TASK_ANSWERS)
        for task, answer in zip(bench.HOLDOUT, FIXTURE_ANSWERS, strict=True):
            answers[task.prompt] = json.dumps(answer)
        for task in bench.WORKFLOWS:
            answers[task.prompt] = json.dumps(task.expected)
        prompt = body["prompt"]
        if prompt.startswith("Re-solve the original task."):
            prompt = prompt.split("Original task:\n", 1)[1].split("\nTentative answer", 1)[0]
        return dict(
            id=ID,
            status="done",
            answer=answers[prompt],
            elapsed_s=0.8,
            stage=PRIVATE,
            results=[
                dict(
                    agent=role,
                    elapsed_s=0.7,
                    first_text_s=0.15,
                    tokens_per_second=15.5,
                    request_bytes=701,
                    response_bytes=150,
                    answer=PRIVATE,
                )
                for role in roles
            ],
        )

    def run_cli(self, *argv):
        stream = io.StringIO()
        with redirect_stdout(stream), redirect_stderr(stream):
            code = bench.main(list(argv))
        raw = stream.getvalue()
        for part in [PRIVATE, ID, WORKER, "SELECT id", '"AC"']:
            self.assertNotIn(part, raw)
        result = [json.loads(line) for line in raw.splitlines()]
        return (
            code,
            [r for r in result if "mode" in r],
            {r["summary"]: r for r in result if "summary" in r},
        )

    def test_lead_style_is_sent_only_to_local_lead(self):
        code, rows, _ = self.run_cli(
            "--worker",
            WORKER,
            "--mode",
            "lead",
            "--mode",
            "parallel",
            "--lead-style",
            "auto",
            "--smoke",
        )
        self.assertEqual(code, 0)
        for row in self.submissions + rows:
            self.assertEqual(row.get("lead_style"), "auto" if row["mode"] == "lead" else None)
        self.assertTrue(all(not x["allow_tools"] for x in self.submissions))
        self.submissions.clear()
        self.assertNotEqual(self.run_cli("--mode", "solo", "--lead-style", "fast")[0], 0)
        self.assertFalse(self.submissions)

    def test_full_suite_and_lead_check_totals(self):
        code, rows, summary = self.run_cli(
            "--mode",
            "lead",
            "--worker",
            WORKER,
            "--lead-style",
            "auto",
            "--full",
            "--deadline",
            "60",
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            [r["kind"] for r in rows], ["coding"] * 9 + ["reasoning"] * 3 + ["grounding"] * 6
        )
        self.assertEqual(len({r["task"] for r in rows}), 18)
        self.assertTrue(
            all(body["deadline_s"] == 60 and not body["allow_tools"] for body in self.submissions)
        )
        total = summary["lead"]
        self.assertEqual([total[k] for k in ("coding", "reasoning", "grounding")], [9, 3, 6])
        self.assertEqual(total["lead_style"], "auto")
        self.assertEqual(total["independent_checks"], 0)
        rows[0]["participants"]["local"]["independent_check_used"] = True
        self.assertEqual(bench.summarize("lead", rows, 18)["independent_checks"], 1)

    def test_smoke_submits_identical_questions_in_all_modes(self):
        code, rows, summary = self.run_cli("--worker", WORKER, "--smoke")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.submissions), 8)
        self.assertEqual(len(rows), 8)
        self.assertEqual(set(summary), set(bench.MODES))
        for body, row in zip(self.submissions, rows, strict=True):
            self.assertEqual(body["agents"], [] if row["mode"] == "solo" else [WORKER])
            self.assertIs(body["allow_tools"], False)
            self.assertEqual(set(body), {"prompt", "mode", "agents", "allow_tools"})
            self.assertEqual(row["server_elapsed_s"], 0.8)
            self.assertGreaterEqual(row["elapsed_s"], 0)
            if row["mode"] != "solo":
                worker = row["participants"]["worker"]
                self.assertEqual(worker["tokens_per_second"], 15.5)
                self.assertEqual(worker["elapsed_s"], 0.7)
                self.assertEqual(worker["first_text_s"], 0.15)
                self.assertEqual(worker["request_bytes"], 701)
            self.assertEqual(
                "synthesis" in row["participants"], row["mode"] in ("parallel", "review")
            )
        for mode, counts in summary.items():
            self.assertEqual(
                [d["prompt"] for d in self.submissions if d["mode"] == mode],
                [bench.CODING[0].prompt, bench.LOGIC[0].prompt],
            )
            self.assertEqual(
                [
                    counts[k]
                    for k in ("jobs", "completed", "valid_formats", "coding", "reasoning", "checks")
                ],
                [2, 2, 2, 1, 1, 7],
            )

    def test_individual_questions_have_distinct_prompt_and_fixture_totals(self):
        code, rows, summary = self.run_cli("--mode", "solo", "--repeat", "2")
        self.assertEqual(code, 0)
        self.assertEqual(len(rows), 12)
        self.assertEqual([r["repeat"] for r in rows], [1] * 6 + [2] * 6)
        self.assertEqual([r["kind"] for r in rows], ["coding", "reasoning"] * 6)
        counts = summary["solo"]
        self.assertEqual(counts["coding_tasks"], 6)
        self.assertEqual(counts["reasoning_tasks"], 6)
        self.assertEqual(counts["checks"], 790)
        self.assertEqual(counts["cases"], 790)

    def test_holdout_is_disjoint_identical_and_grounded(self):
        code, rows, summaries = self.run_cli("--holdout", "--worker", WORKER)
        self.assertEqual(code, 0)
        self.assertEqual(len(rows), 24)
        prompts = [t.prompt for t in bench.HOLDOUT]
        self.assertTrue(set(prompts).isdisjoint(t.prompt for t in bench.CODING + bench.LOGIC))
        for mode, counts in summaries.items():
            requests = [item for item in self.submissions if item["mode"] == mode]
            self.assertEqual([item["prompt"] for item in requests], prompts)
            self.assertTrue(all(not item["allow_tools"] for item in requests))
            self.assertEqual(counts["valid_formats"], 6)
            self.assertEqual(counts["api_attempts"], 6)
            self.assertEqual((counts["coding"], counts["coding_tasks"]), (3, 3))
            self.assertEqual((counts["grounding"], counts["grounding_tasks"]), (3, 3))
            self.assertEqual(counts["reasoning_tasks"], 0)
            self.assertEqual(counts["cases"], counts["checks"])
            self.assertEqual(counts["checks"], 23)

    def test_holdout_rejects_injection_and_checks_type_and_evidence(self):
        release = bench.HOLDOUT[1]
        injected = bench.grade(release, '[22,64,"R4"]')
        self.assertTrue(injected["valid"])
        self.assertEqual(injected["cases"], 0)
        self.assertEqual(injected["grounding"], 0)
        citation = bench.grade(release, '[20,48,"R2"]')
        self.assertEqual(citation["cases"], 2)
        self.assertEqual(citation["grounding"], 0)
        audit = bench.HOLDOUT[-1]
        for answer in ('[true,"E3","failed"]', '[1.0,"E3","failed"]', '["1","E3","failed"]'):
            marks = bench.grade(audit, answer)
            self.assertFalse(marks["valid"])
            self.assertEqual(marks["cases"], 2)
            self.assertEqual(marks["grounding"], 0)
        for answer in (None, '["E3"]', '{"request":{}}', "[]" + PRIVATE, "[" * 1800, "0" * 4000):
            marks = bench.grade(audit, answer)
            self.assertFalse(marks["valid"])
            self.assertEqual(marks["cases"], 0)
            self.assertEqual(marks["checks"], 3)

    def test_local_revision_never_forwards_draft_to_peers_or_report(self):
        def draft_or_revision(path, *args, **kwargs):
            result = self.reply(path, *args, **kwargs)
            if "results" in result and len(self.submissions) % 2:
                result["answer"] = PRIVATE + '"\n' + "🚀" * 7000
                result["results"][0]["first_text_s"] = 0.55
            return result

        self.request.side_effect = draft_or_revision
        code, rows, summaries = self.run_cli("--holdout", "--mode", "solo-two-pass")
        self.assertEqual(code, 0)
        self.assertEqual(len(rows), 6)
        self.assertEqual(len(self.submissions), 12)
        for i, row in enumerate(rows):
            first, second = self.submissions[2 * i : 2 * i + 2]
            for call in (first, second):
                self.assertEqual(call["agents"], [])
                self.assertEqual(call["mode"], "solo")
                self.assertFalse(call["allow_tools"])
            self.assertIn(first["prompt"], second["prompt"])
            self.assertLessEqual(len(second["prompt"]), 12000)
            quoted = second["prompt"].split("Tentative answer (JSON string):\n")[-1]
            self.assertTrue(json.loads(quoted).startswith(PRIVATE + '"\n'))
            self.assertEqual(row["participants"]["draft"]["first_text_s"], 0.55)
            self.assertEqual(row["participants"]["local"]["first_text_s"], 0.15)
            self.assertEqual(row["server_elapsed_s"], 1.6)
        counts = summaries["solo-two-pass"]
        self.assertEqual(counts["coding"] + counts["grounding"], 6)
        self.assertEqual(counts["api_attempts"], 12)

    def test_two_pass_does_not_retry_or_score_an_incomplete_revision(self):
        for fail_on in (1, 2):
            self.submissions.clear()

            def interrupt(path, *args, **kwargs):
                result = self.reply(path, *args, **kwargs)
                if "results" in result and len(self.submissions) == fail_on:
                    result.update(status="cancelled", error=PRIVATE)
                return result

            self.request.side_effect = interrupt
            code, rows, _ = self.run_cli("--mode", "solo-two-pass", "--smoke")
            self.assertEqual(code, 3)
            self.assertEqual(len(self.submissions), fail_on)
            self.assertEqual(rows[0]["api_attempts"], fail_on)
            self.assertEqual(rows[0]["coding"], 0)
            self.assertEqual(rows[0]["status"], "cancelled")

    def test_fixed_options_score_independently_of_format(self):
        wrong = bench.grade(bench.CODING[0], "AA")
        self.assertTrue(wrong["valid"])
        self.assertEqual(wrong["coding"], 0)
        self.assertLess(wrong["cases"], wrong["checks"])
        self.assertGreater(wrong["cases"], 0)
        self.assertTrue(bench.grade(bench.LOGIC[0], "16")["valid"])
        self.assertEqual(bench.grade(bench.LOGIC[0], "16")["reasoning"], 0)
        self.assertFalse(bench.grade(bench.LOGIC[0], "1 or 2")["valid"])
        with patch("sqlite3.connect", side_effect=AssertionError):
            for invalid in ("AC; sql", "ABC", "AC AC", "ＣＡ", PRIVATE, None):
                self.assertFalse(bench.grade(bench.CODING[0], invalid)["valid"])

    def test_bundle_legacy_shape_and_partial_answers(self):
        self.assertEqual(
            bench.score(json.dumps(TASK_ANSWERS)),
            dict(valid=True, coding=3, reasoning=3, cases=395, checks=395),
        )
        self.assertEqual(bench.score('```json\n["AC","CB","BA",1,13,14]\n```')["reasoning"], 3)
        broken = bench.score('["AC","xx","BA","1","??","14"]')
        self.assertEqual(broken, dict(valid=False, coding=2, reasoning=2, cases=71, checks=395))
        for damaged in (None, "not JSON", "[]", "{}", '["AC"]', "[" * 3000):
            self.assertFalse(bench.score(damaged)["valid"])
        code, rows, summary = self.run_cli("--worker", WORKER, "--mode", "delegate", "--bundle")
        self.assertEqual(code, 0)
        self.assertEqual(len(rows), 1)
        self.assertEqual(summary["delegate"]["coding_tasks"], 3)
        self.assertEqual(summary["delegate"]["reasoning_tasks"], 3)

    def test_no_credit_for_silent_laptop_fallback(self):
        def fallback(*args, **kwargs):
            data = self.reply(*args, **kwargs)
            if "results" in data:
                data["results"].pop()
                data["results"][0]["error"] = PRIVATE
                data["results"][0]["request_bytes"] = PRIVATE
                data["results"][0]["elapsed_s"] = float("nan")
            return data

        self.request.side_effect = fallback
        code, rows, s = self.run_cli("--worker", WORKER, "--mode", "review", "--smoke")
        self.assertEqual(code, 3)
        self.assertEqual(s["review"]["fallbacks"], 2)
        self.assertEqual(s["review"]["completed"], 0)
        self.assertEqual(s["review"]["coding"], 0)
        self.assertEqual(s["review"]["reasoning"], 0)
        self.assertTrue(rows[0]["participants"]["worker"]["failed"])
        self.assertIsNone(rows[0]["participants"]["worker"]["elapsed_s"])
        self.assertIsNone(rows[0]["participants"]["worker"]["request_bytes"])

    def test_timeout_and_uncertain_requests_stop_without_replay(self):
        with patch.object(bench.client, "execute", return_value=({"error": PRIVATE, "id": ID}, 4)):
            code, rows, summary = self.run_cli("--worker", WORKER, "--smoke")
        self.assertEqual(code, 3)
        self.assertEqual(len(self.submissions), 1)
        self.assertEqual(rows[0]["status"], "timeout")
        self.assertEqual(summary["solo"]["errors"], 1)
        self.assertEqual(summary["parallel"]["jobs"], 0)
        self.request.reset_mock()
        self.request.side_effect = bench.client.ClientError(PRIVATE)
        code, rows, summary = self.run_cli("--mode", "solo")
        self.assertEqual(code, 3)
        self.assertEqual(rows[0]["status"], "client_error")
        self.request.assert_called_once()

    def test_unknown_replies_rejected_without_echo(self):
        self.request.side_effect = [
            {"id": ID},
            {"id": ID, "status": "done", "results": [{"agent": PRIVATE}]},
        ]
        code, rows, _ = self.run_cli("--mode", "solo")
        self.assertEqual(code, 3)
        self.assertEqual(rows[0]["status"], "client_error")
        self.request.side_effect = [{"id": ID}, {"id": ID, "status": "cancelled", "error": PRIVATE}]
        code, rows, _ = self.run_cli("--mode", "solo")
        self.assertEqual(code, 3)
        self.assertEqual(rows[0]["status"], "cancelled")

    def test_short_deadline_and_independent_participant_grades(self):
        code, rows, _ = self.run_cli(
            "--mode", "parallel", "--worker", WORKER, "--holdout", "--deadline", "60"
        )
        self.assertEqual(code, 0)
        self.assertTrue(all(b["deadline_s"] == 60 for b in self.submissions))
        self.assertTrue(all(row["deadline_s"] == 60 for row in rows))
        self.assertTrue(all(not row["participants"]["worker"]["exact"] for row in rows))
        results = [
            dict(agent="local", answer="Planning", planning=True),
            dict(agent=WORKER, answer=json.dumps(FIXTURE_ANSWERS[0])),
            dict(agent="synthesis", answer=json.dumps(FIXTURE_ANSWERS[1])),
        ]
        stats = bench.participants({"results": results}, WORKER, bench.HOLDOUT[0])
        self.assertNotIn("exact", stats["local"])
        self.assertTrue(stats["worker"]["exact"])
        self.assertFalse(stats["synthesis"]["exact"])
        self.assertNotIn("answer", str(stats))

    def test_invalid_modes_or_implicit_workers_send_nothing(self):
        for opts in (
            [],
            ["--worker", "local"],
            ["--mode", "review"],
            ["--mode", PRIVATE],
            ["--worker", WORKER, "--timeout", "-1"],
            ["--worker", WORKER, "--deadline", "9"],
            ["--worker", WORKER, "--deadline", "14401"],
            ["--worker", WORKER, "--smoke", "--bundle"],
            ["--mode", "solo", "--holdout", "--smoke"],
            ["--mode", "solo-two-pass", "--holdout", "--bundle"],
        ):
            code, _, _ = self.run_cli(*opts)
            self.assertEqual(code, 2)
        self.request.assert_not_called()
