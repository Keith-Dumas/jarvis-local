"""Synthetic independent agents. No local model or live devices needed."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_cloud_team

from jarvis import agent_lead, agents

TASK = "Calculate an answer. Reply with one JSON value only. No markdown or explanation."


class Contracts(unittest.TestCase):
    def test_only_explicit_responses(self):
        for query in [TASK, "Output only JSON.", "Please provide a single JSON value."]:
            self.assertEqual(agent_lead.output_format(query), "JSON value")
        for query in [
            "Write a function to return JSON.",
            "Explain JSON values.",
            "Return JSON and then explain.",
        ]:
            self.assertEqual(agent_lead.output_format(query), "")
        self.assertEqual(agent_lead.output_format("Return only a JSON array."), "JSON array")

    def test_matching_preserves_types_and_order(self):
        def same(a, b):
            return agent_lead.same_answer("JSON value", a, b)

        self.assertTrue(same(' {"a":1, "b":[null,true]} ', '{"b":[null,true],"a":1}'))
        self.assertTrue(same("null", "null"))
        for left, right in [
            ("1", "true"),
            ("1", "1.0"),
            ("[1]", '["1"]'),
            ("[1,2]", "[2,1]"),
            ("0.10000000000000000001", "0.10000000000000000002"),
            ("false", "0"),
            ('{"x":1,"x":2}', '{"x":2}'),
            ("NaN", "NaN"),
            ("", ""),
        ]:
            self.assertFalse(same(left, right))
        for raw in ['{"x":{"id":1,"id":2}}', "Infinity", "[" * 1800 + "]" * 1800, "null 0"]:
            self.assertFalse(agent_lead.matches_format("JSON value", raw))

    def test_no_implicit_votes_for_text(self):
        self.assertFalse(agent_lead.same_answer("", "same", "same"))


class DecisionTests(test_cloud_team.TeamFixture):
    def exercise(self, own, replies, final="[2]", *, style="auto", deadline=220, task=TASK):
        def peer(name, *_args, **kw):
            r = replies[name]
            if r is None:
                raise TimeoutError()
            return dict(answer=r)

        def local(prompt, **kw):
            if kw.get("planning"):
                return dict(answer="V" * len(replies))
            return dict(answer=final if kw.get("final") else own)

        self.laptop.side_effect = local
        self.worker.side_effect = peer
        key = self.team.start(task, "lead", list(replies), lead_style=style, deadline_s=deadline)[
            "id"
        ]
        return self.complete(key)

    def test_every_selected_worker_agrees_no_rewrite(self):
        mine = '{"b": [true,1], "a": false}'
        theirs = '{"a":false,"b":[true,1]}'
        result = self.exercise(mine, dict(spruce=theirs, birch=theirs))
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["answer"], mine)
        self.assertEqual(result["assignment_source"], "local_rules")
        self.assertEqual(result["lead_checks"]["matched_laptop"], 2)
        self.assertTrue(result["lead_checks"]["agreement"])
        self.assertTrue(result["results"][-1]["agreement"])
        self.assertNotIn("generated_tokens", result["results"][-1])
        self.assertEqual(self.laptop.call_count, 1)
        self.assertTrue(self.laptop.call_args.kwargs["reason_draft"])
        self.assertEqual(self.worker.call_count, 2)
        for call in self.worker.call_args_list:
            self.assertNotIn(mine, call.args[1])
        self.post.assert_not_called()

    def test_conflict_uses_final_review_without_an_extra_worker_call(self):
        # A random job ID can contain any short sequence of decimal digits.
        marker = "draft-only-sprig"
        draft = json.dumps([marker])
        result = self.exercise(draft, dict(spruce="[1]", birch="[2]"))
        self.assertEqual(result["answer"], "[2]")
        self.assertEqual(result["laptop_check"], "used")
        checks = result["lead_checks"]
        self.assertEqual(checks["disagreed"], 2)
        self.assertFalse(checks["final_matches_laptop"])
        self.assertEqual(checks["final_matches_workers"], 1)
        self.assertFalse(checks["agreement"])
        self.assertNotIn(marker, json.dumps(result))
        self.assertEqual(self.laptop.call_count, 2)
        self.assertEqual(self.worker.call_count, 2)
        prompt = self.laptop.call_args.args[0]
        self.assertIn("Recompute", prompt)
        self.assertIn(json.dumps(draft), prompt)
        self.assertNotIn("spruce", prompt)

    def test_disagreement_is_not_decided_by_majority(self):
        r = self.exercise("[1]", dict(spruce="[1]", birch="[3]"))
        self.assertEqual(r["answer"], "[2]")
        self.assertEqual(r["lead_checks"]["matched_laptop"], 1)
        self.assertFalse(r["lead_checks"]["final_matches_laptop"])
        self.assertEqual(r["lead_checks"]["final_matches_workers"], 0)

    def test_missing_workers_and_invalid_formats_still_require_synthesis(self):
        for value in (None, "malformed", '{"request":"bad"}', '{"a":1,"a":2}'):
            with self.subTest(value=value):
                r = self.exercise("[1]", dict(spruce="[1]", birch=value))
                self.assertEqual(r["answer"], "[2]")
                self.assertEqual(r["lead_checks"]["usable"], 1)
                self.assertFalse(r["lead_checks"]["agreement"])
                self.assertNotIn("malformed", self.laptop.call_args.args[0])
                self.assertNotIn('request":', self.laptop.call_args.args[0])

    def test_invalid_private_draft_does_not_leak_or_block_review(self):
        job = self.exercise("noisy private draft", dict(spruce="[2]"))
        self.assertNotIn("noisy private draft", json.dumps(job) + self.laptop.call_args.args[0])
        self.assertEqual(job["laptop_check"], "skipped")
        self.assertNotIn("matched_laptop", job["lead_checks"])

    def test_thorough_does_not_shortcut(self):
        r = self.exercise("[1]", dict(spruce="[1]"), style="thorough")
        self.assertEqual(r["answer"], "[2]")
        self.assertEqual(self.laptop.call_count, 3)
        self.assertFalse(r["lead_checks"]["agreement"])

    def test_ordinary_prose_is_not_a_contract(self):
        job = self.exercise("hi", dict(spruce="hi"), "hello", task="Greet me.")
        self.assertEqual(job["answer"], "hello")
        self.assertNotIn("matched_laptop", job["lead_checks"])

    def test_deadline_preserves_final_review(self):
        with patch.object(agents, "time", SimpleNamespace(monotonic=lambda: 100)):
            self.exercise("1", dict(spruce="2"), deadline=220)
        first, last = self.laptop.call_args_list
        # Keep the standard 65% share for a 220-second task, even for JSON.
        self.assertEqual(first.kwargs["deadline"], 100 + 220 * 0.65)
        self.assertEqual(last.kwargs["deadline"], 320)

    def test_build_draft_has_space_for_source_but_keeps_the_review_deadline(self):
        with patch.object(agents, "time", SimpleNamespace(monotonic=lambda: 100)):
            job = self.exercise(
                "fn main() {}",
                dict(spruce="plan"),
                deadline=300,
                task="Create demo.rs in the workspace",
            )
        draft, final = self.laptop.call_args_list
        self.assertTrue(draft.kwargs["reason_draft"])
        self.assertEqual(draft.kwargs["limit"], 2048)
        self.assertLess(draft.kwargs["deadline"], final.kwargs["deadline"])
        self.assertTrue(final.kwargs["final"])
        self.assertEqual(job["laptop_check"], "used")

    def test_waiting_is_distinct_from_skipping_and_discloses_no_draft(self):
        from threading import Event

        gate = Event()
        witness = []

        def peer(*args, **kwargs):
            gate.wait(1)
            return {"answer": "[7]"}

        def local(prompt, **kwargs):
            if kwargs.get("draft"):
                return {
                    "answer": '["draft-only-orchid"]',
                    "generated_tokens": 101,
                    "token_limit": 768,
                }
            return {"answer": "[8]"}

        original = self.team.get
        self.laptop.side_effect = local
        self.worker.side_effect = peer
        key = self.team.start(TASK, "lead", ["spruce"], lead_style="auto")["id"]
        import time
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=1) as executor:
            task = executor.submit(self.complete, key)
            try:
                for _ in range(100):
                    snapshot = original(key)
                    if snapshot.get("laptop_check") == "ready":
                        witness.append(snapshot)
                        break
                    time.sleep(0.004)
            finally:
                gate.set()
            job = task.result(timeout=2)
        self.assertTrue(witness)
        self.assertNotIn("draft-only-orchid", json.dumps(witness))
        self.assertEqual(witness[0]["laptop_check_generated_tokens"], 101)
        self.assertEqual(job["laptop_check"], "used")

    def test_cutoff_is_reported_and_never_quoted(self):
        self.laptop.side_effect = [
            {
                "answer": "private cutoff",
                "partial": True,
                "generated_tokens": 64,
                "token_limit": 64,
            },
            {"answer": "[4]"},
        ]
        self.worker.return_value = {"answer": "[4]"}
        key = self.team.start(TASK, "lead", ["spruce"], lead_style="auto")["id"]
        job = self.complete(key)
        self.assertEqual(job["laptop_check_reason"], "limit")
        self.assertNotIn("private cutoff", json.dumps(job) + self.laptop.call_args.args[0])
