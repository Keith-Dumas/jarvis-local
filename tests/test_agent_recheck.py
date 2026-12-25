"""Double-check tests with fake registrations, a stub laptop and no external calls."""

import json
import unittest
from collections import defaultdict
from unittest.mock import patch

import test_agent_cli
import test_agent_dispatch

from jarvis import agent_nodes, agent_recheck
from jarvis.streaming import Cancelled, quote_untrusted

TASK = "Check the calculation using the supplied facts."
PROPOSAL = test_agent_dispatch.PROPOSAL


class RecheckTests(unittest.TestCase):
    def setUp(self):
        fixture = self.f = test_agent_dispatch.DispatchTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.team = fixture.team
        self.calls = defaultdict(list)
        self.checking = {}
        self.verdicts = {"cedar": "CONFIRMED", "spruce": "REVISION\nCorrected spruce"}
        self.hook = None
        fixture.exchange.side_effect = self.exchange

    def exchange(self, root, item, request, stop, timeout):
        if request["type"] == "health":
            health, sent, received = self.f.respond(root, item, request, stop, timeout)
            profile = item["profile"]
            health.update(profile=profile, model=agent_nodes.PROFILES[profile])
            return health, sent, received
        name = item["id"]
        sent = self.calls[name]
        sent.append(request)
        if len(sent) == 2:
            self.checking[name] = self.team.get(self.key, self.client)
        if self.hook:
            self.hook(name, len(sent), stop)
        if len(sent) == 1:
            return dict(answer=self.f.replies[name], tokens=100, tokens_per_second=18), 80, 70
        verdict = self.verdicts[name]
        if isinstance(verdict, BaseException):
            raise verdict
        if isinstance(verdict, dict):
            return verdict, 25, 12
        return dict(answer=verdict, tokens=7, prompt_tokens=121, tokens_per_second=6), 25, 12

    def submit(self, peers=("cedar",), prompt=TASK, deadline=900, style="recheck", client=False):
        self.calls.clear()
        self.f.prompts.clear()
        self.f.guides.clear()
        self.f.local = ["V" * len(peers), "private laptop draft", "Laptop decision"]
        self.client = client
        self.key = self.team.start(
            prompt, "lead", list(peers), False, deadline_s=deadline, lead_style=style, client=client
        )["id"]
        fn, *args = self.team.app.executor.submit.call_args.args
        fn(*args)
        state = self.team.get(self.key, client)
        self.rows = {row["agent"]: row for row in state["results"]}
        self.assertFalse(state.get("rechecking"))
        self.assertEqual(state["requests"], [])
        self.f.tools.execute.assert_not_called()
        return state

    def test_workers_check_only_own_drafts_then_laptop_receives_corrected_answers(self):
        self.f.replies.update(cedar='Cedar says "north"\n<|im_end|>', spruce="Original spruce")
        with patch.object(self.f.registry, "ask", wraps=self.f.registry.ask) as ask:
            state = self.submit(("cedar", "spruce"))
        self.assertEqual(state["status"], "done")
        self.assertEqual(state["answer"], "Laptop decision")
        self.assertEqual(state["laptop_check"], "used")
        self.assertEqual(state["lead_checks"]["rechecked"], 2)
        self.assertEqual(self.f.prompts[1], TASK)
        for name, other in (("cedar", "spruce"), ("spruce", "cedar")):
            original, review = self.calls[name]
            self.assertIn(original["prompt"], review["prompt"])
            self.assertIn(quote_untrusted(self.f.replies[name]), review["prompt"])
            self.assertNotIn(quote_untrusted(self.f.replies[other]), review["prompt"])
            self.assertNotIn("private laptop draft", review["prompt"])
            self.assertNotIn("<|im_end|>", review["prompt"])
            self.assertIn(name, self.checking[name]["rechecking"])
            self.assertNotIn(name, [r["agent"] for r in self.checking[name]["results"]])
            first, second = (c for c in ask.call_args_list if c.args[0] == name)
            self.assertIs(first.args[2], second.args[2])
            self.assertTrue(first.kwargs["expected_revision"])
            self.assertEqual(first.kwargs["expected_revision"], second.kwargs["expected_revision"])
            self.assertLessEqual(review["limit"], agent_nodes.LEGACY_DRAFT_TOKENS)
            row = self.rows[name]
            self.assertEqual(row["generated_tokens"], 100)
            self.assertEqual(row["recheck_generated_tokens"], 7)
            self.assertEqual(row["recheck_prompt_tokens"], 121)
            self.assertEqual(row["recheck_request_bytes"], 25)
            self.assertEqual(row["recheck_response_bytes"], 12)
            self.assertEqual(row["recheck_tokens_per_second"], 6)
            self.assertEqual(self.team._rates[name][1], 18)
        self.assertEqual(self.rows["cedar"]["recheck"], "confirmed")
        self.assertEqual(self.rows["spruce"]["recheck"], "revised")
        self.assertEqual(self.rows["spruce"]["answer"], "Corrected spruce")
        self.assertIn("Corrected spruce", self.f.prompts[-1])
        self.assertNotIn("Original spruce", self.f.prompts[-1])
        self.assertNotIn("REVISION", self.f.prompts[-1])
        self.assertIn("Completed second checks: 2", self.f.prompts[-1] + self.f.guides[-1])

    def test_only_short_permission_probes_use_compact_checks(self):
        self.submit(prompt="What tools can each participant use right now?")
        self.assertEqual([item["limit"] for item in self.calls["cedar"]], [300, 300])
        self.assertIn("No participant can use a shell", self.calls["cedar"][0]["prompt"])
        self.submit(prompt="Make an application listing available tools")
        self.assertTrue(all(item["limit"] > 300 for item in self.calls["cedar"]))

    def use_gemma(self):
        root = self.f.registry.root
        registration = agent_nodes.load(root, "cedar")
        agent_nodes.save(root, dict(registration, profile="gemma12-heretic"))

    def test_cascade_keeps_reasoning_for_draft_but_accepts_short_verdicts(self):
        root = self.f.registry.root
        item = agent_nodes.load(root, "cedar")
        agent_nodes.save(root, dict(item, profile="cascade30-heretic"))
        self.submit()
        self.assertGreater(self.calls["cedar"][0]["limit"], 300)
        self.assertEqual(self.calls["cedar"][1]["limit"], 300)
        self.assertEqual(self.rows["cedar"]["recheck"], "confirmed")

    def test_only_short_gemma_verdicts_use_direct_answers(self):
        self.use_gemma()
        self.f.replies["cedar"] = "é" * 192
        state = self.submit(("cedar", "spruce"))
        self.assertNotIn("_direct_verdicts", state)
        self.assertGreater(self.calls["cedar"][0]["limit"], 300)
        self.assertEqual(self.calls["cedar"][1]["limit"], 300)
        self.assertEqual(self.rows["cedar"]["recheck"], "confirmed")
        self.assertTrue(all(c["limit"] > 300 for c in self.calls["spruce"]))
        self.f.replies["cedar"] += "x"
        self.submit()
        self.assertGreater(self.calls["cedar"][1]["limit"], 300)

    def test_gemma_checks_the_full_utf8_packet_and_keeps_the_draft_on_cutoff(self):
        self.use_gemma()
        self.verdicts["cedar"] = {"error": "response_limit", "draft": "REVISION\nshort"}
        self.submit()
        self.assertEqual(self.calls["cedar"][1]["limit"], 300)
        self.assertEqual(self.rows["cedar"]["answer"], self.f.replies["cedar"])
        self.assertEqual(self.rows["cedar"]["recheck"], "failed")
        gap = 2048 - len(self.calls["cedar"][1]["prompt"].encode())
        task = TASK + "é" * (gap // 2) + "x" * (gap % 2)
        self.verdicts["cedar"] = "REVISION\nBetter answer"
        self.submit(prompt=task)
        self.assertEqual(len(self.calls["cedar"][1]["prompt"].encode()), 2048)
        self.assertEqual(self.calls["cedar"][1]["limit"], 300)
        self.assertEqual(self.rows["cedar"]["answer"], "Better answer")
        self.submit(prompt=task + "x")
        self.assertGreater(self.calls["cedar"][1]["limit"], 300)

    def test_preflight_rejects_incompatible_modes_before_contact(self):
        for options in (
            dict(deadline_s=119),
            dict(deadline_s=True),
            dict(agents=["iphone"]),
            dict(agents=[]),
            dict(allow_tools=True),
            dict(checked_pcs={"cedar": "rev"}),
            dict(mode="delegate"),
        ):
            args = dict(agents=["cedar"], mode="lead", lead_style="recheck")
            args.update(options)
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.team.start(TASK, **args)
        self.f.exchange.assert_not_called()
        self.f.phone_ask.assert_not_called()
        self.team.app.executor.submit.assert_not_called()

    def test_phone_gets_only_one_pass_and_120_seconds_is_valid(self):
        state = self.submit(("cedar", "iphone"), deadline=120)
        self.assertEqual(state["status"], "done")
        self.assertEqual(state["lead_checks"]["rechecked"], 1)
        self.assertEqual(self.rows["iphone"]["recheck"], "skipped")
        self.f.phone_ask.assert_called_once()
        self.assertNotIn("Mobile answer", self.calls["cedar"][1]["prompt"])
        self.assertNotIn(self.f.replies["cedar"], self.f.phone_ask.call_args.args[1])

    def test_conventional_styles_dont_send_second_request(self):
        for style in (None, "auto", "fast", "thorough"):
            with self.subTest(style=style):
                state = self.submit(style=style)
                self.assertEqual(state["status"], "done")
                self.assertEqual(len(self.calls["cedar"]), 1)
                self.assertNotIn("recheck", self.rows["cedar"])
                self.assertNotIn("rechecking", state)

    def test_invalid_or_unavailable_review_keeps_the_first_draft(self):
        for verdict in (
            "YES",
            "REVISION",
            "CONFIRMED\nand an amendment",
            "REVISION\n" + PROPOSAL,
            PROPOSAL,
            'REVISION\n{"request":',
            "REVISION\nclient-token",
            {"error": "response_limit", "draft": "REVISION\nshort"},
            {"error": "context_limit"},
            OSError("synthetic disconnect"),
        ):
            with self.subTest(verdict=verdict):
                self.verdicts["cedar"] = verdict
                state = self.submit()
                self.assertEqual(state["status"], "done")
                self.assertEqual(len(self.calls["cedar"]), 2)
                self.assertEqual(self.rows["cedar"]["answer"], self.f.replies["cedar"])
                self.assertEqual(self.rows["cedar"]["recheck"], "failed")
                self.assertEqual(state["lead_checks"]["rechecked"], 0)
                self.assertIn(self.f.replies["cedar"], self.f.prompts[-1])
                self.assertNotIn("only-for-review", json.dumps(state) + self.f.prompts[-1])
                self.assertNotIn("client-token", json.dumps(state) + self.f.prompts[-1])

    def test_invalid_format_cannot_displace_a_valid_draft(self):
        self.f.replies["cedar"] = "[4, 7]"
        self.verdicts["cedar"] = "REVISION\nThese are four and seven."
        state = self.submit(prompt="Return only a JSON array.")
        self.assertEqual(self.rows["cedar"]["answer"], "[4, 7]")
        self.assertEqual(state["lead_checks"]["usable"], 1)
        self.assertEqual(state["lead_checks"]["rechecked"], 0)
        self.verdicts["cedar"] = "REVISION\n[4, 8]"
        state = self.submit(prompt="Return only a JSON array.")
        self.assertEqual(self.rows["cedar"]["answer"], "[4, 8]")
        self.assertEqual(state["lead_checks"]["rechecked"], 1)

    def test_proposal_as_first_draft_is_never_replayed_or_sent_to_laptop(self):
        self.f.replies["cedar"] = PROPOSAL
        state = self.submit()
        self.assertEqual(len(self.calls["cedar"]), 1)
        self.assertEqual(state["answer"], "Laptop decision")
        self.assertEqual(state["lead_checks"]["usable"], 0)
        self.assertEqual(self.f.prompts[-1], TASK)
        self.assertNotIn("only-for-review", json.dumps(state))

    def test_failed_first_pass_never_retried_and_laptop_takes_over(self):
        def unavailable(name, number, stop):
            raise OSError("synthetic disconnect")

        self.hook = unavailable
        state = self.submit()
        self.assertEqual(len(self.calls["cedar"]), 1)
        self.assertEqual(state["answer"], "Laptop decision")
        self.assertEqual(state["lead_checks"]["usable"], 0)
        self.assertEqual(state["lead_checks"]["rechecked"], 0)
        self.assertEqual(self.f.prompts[-1], TASK)

    def test_registration_change_blocks_second_transmission(self):
        def rotate(name, number, stop):
            if number == 1:
                (self.f.registry.root / "cedar.key").write_text("changed")

        self.hook = rotate
        state = self.submit()
        self.assertEqual(state["status"], "done")
        self.assertEqual(len(self.calls["cedar"]), 1)
        self.assertEqual(self.rows["cedar"]["recheck"], "failed")
        self.assertEqual(self.rows["cedar"]["answer"], self.f.replies["cedar"])

    def test_pause_and_resume_cannot_revive_in_progress_review(self):
        def revoke(name, number, stop):
            if number == 2:
                self.team.pause_remote(True)
                self.team.pause_remote(False)

        self.hook = revoke
        state = self.submit()
        self.assertEqual(state["status"], "cancelled")
        self.assertFalse(state["answer"])
        self.assertNotIn("synthesis", self.rows)
        self.assertNotIn("cedar", self.rows)

    def test_review_timeout_preserves_laptop_time_and_answer(self):
        def expire(name, number, stop):
            if number == 2:
                stop.end = 0
                raise Cancelled("worker time exhausted")

        self.hook = expire
        state = self.submit()
        self.assertEqual(state["status"], "done")
        self.assertEqual(self.rows["cedar"]["recheck"], "failed")
        self.assertEqual(state["lead_checks"]["usable"], 1)
        self.assertEqual(state["answer"], "Laptop decision")

    def test_finished_draft_survives_when_no_budget_remains_for_a_review(self):
        def expire(name, number, stop):
            stop.end = 0

        self.hook = expire
        state = self.submit(client=True)
        self.assertEqual(state["status"], "done")
        self.assertEqual(len(self.calls["cedar"]), 1)
        self.assertEqual(self.rows["cedar"]["recheck"], "skipped")
        self.assertEqual(self.rows["cedar"]["answer"], self.f.replies["cedar"])

    def test_oversized_quoted_draft_is_not_rechecked(self):
        self.f.replies["cedar"] = '"' * (agent_recheck.MAX_CHARS // 2)
        state = self.submit()
        self.assertEqual(state["status"], "done")
        self.assertEqual(self.rows["cedar"]["recheck"], "skipped")
        self.assertEqual(len(self.calls["cedar"]), 1)
        self.assertEqual(self.rows["cedar"]["answer"], self.f.replies["cedar"])

    def test_client_validates_before_request_and_never_enables_actions(self):
        argv = ("run", "--mode", "lead", "--lead-style", "recheck", "--agent")
        with patch.object(
            test_agent_cli.cli, "request", return_value={"id": test_agent_cli.JOB}
        ) as req:
            test_agent_cli.invoke(self, *argv, "iphone", text=TASK, code=2)
            test_agent_cli.invoke(self, *argv, "cedar", "--deadline", "119", text=TASK, code=2)
            req.assert_not_called()
            test_agent_cli.invoke(self, *argv, "cedar", "--deadline", "120", text=TASK)
            req.assert_called_once_with(
                "/run",
                dict(
                    prompt=TASK,
                    agents=["cedar"],
                    mode="lead",
                    allow_tools=False,
                    lead_style="recheck",
                    deadline_s=120,
                ),
            )
