"""Lead policy regressions. Synthetic workers, model replies and clock, with no server."""

import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_agent_dispatch
import test_cloud_team

from jarvis import agent_lead, agents, qwen4
from jarvis.streaming import Cancelled, StreamError
from jarvis.web import Handler

TASK = "Find the boundary case in the fictional sample."
CHECK = "Laptop independent candidate"
FINAL = "Laptop verified final"


class LeadStrategyTests(test_cloud_team.TeamFixture):
    def setUp(self):
        super().setUp()
        self.laptop.side_effect = self.local
        self.worker.side_effect = lambda name, *_args, **_kw: {"answer": f"{name} suggestion"}

    def local(self, task, **options):
        if options.get("planning"):
            return {"answer": "V" * len(self.team.running["_roles"])}
        return {"answer": FINAL if options.get("final") else CHECK}

    def queue(self, style, peers=("spruce",), **kwargs):
        return self.team.start(TASK, "lead", list(peers), lead_style=style, **kwargs)["id"]

    def run_lead(self, style, peers=("spruce",), **kwargs):
        return self.complete(self.queue(style, peers, **kwargs))

    def stages(self):
        return [
            "plan" if c.kwargs.get("planning") else "final" if c.kwargs.get("final") else "check"
            for c in self.laptop.call_args_list
        ]

    def test_legacy_omitted_and_null_keep_original_planner_without_check(self):
        for parameters in ({}, {"lead_style": None}):
            with self.subTest(parameters=parameters):
                self.laptop.reset_mock()
                key = self.team.start(TASK, "lead", ["spruce"], **parameters)["id"]
                job = self.complete(key)
                self.assertEqual(self.stages(), ["plan", "final"])
                self.assertEqual(job["assignment_source"], "laptop")
                self.assertEqual(job["answer"], FINAL)
                self.assertNotIn(CHECK, self.laptop.call_args.args[0])

    def test_fast_is_deterministic_with_multiple_selected_capabilities(self):
        self.peers[0]["capabilities"] = ["coding"]
        self.peers[1]["capabilities"] = ["review"]
        for _ in range(2):
            self.laptop.reset_mock()
            self.worker.reset_mock()
            job = self.run_lead("fast", ("spruce", "birch"))
            self.assertEqual(job["assignment_source"], "local_rules")
            self.assertEqual(
                job["assignments"], {"spruce": "Implementation", "birch": "Verification"}
            )
            self.assertEqual(self.stages(), ["final"])
            self.assertNotEqual(job.get("laptop_check"), "used")
            self.assertEqual(job["answer"], FINAL)
            self.assertCountEqual(
                [c.args[0] for c in self.worker.call_args_list], ["spruce", "birch"]
            )
            for text in (TASK, "spruce suggestion", "birch suggestion"):
                self.assertIn(text, self.laptop.call_args.args[0])
            self.assertTrue(self.laptop.call_args.kwargs["fast"])
            self.assertEqual(job["laptop_check"], "skipped")
            self.assertNotIn(CHECK, self.laptop.call_args.args[0])
        self.phone.assert_not_called()
        self.post.assert_not_called()

    def test_fast_small_structured_worker_check_preserves_other_budgets(self):
        task = "Sort [3, 2]. Give only its output as a JSON array."
        for style, prompt, short in (
            ("fast", task, True),
            ("auto", task, False),
            ("thorough", task, False),
            ("fast", "Generate 500 values. Give only its output as a JSON array.", False),
        ):
            with self.subTest(style=style, prompt=prompt):
                self.worker.reset_mock()
                self.worker.side_effect = lambda *a, **kw: {"answer": "[2,3]"}
                job = self.complete(
                    self.team.start(prompt, "lead", ["spruce"], lead_style=style)["id"]
                )
                self.assertEqual(job["lead_checks"]["output_format"], "JSON array")
                self.worker.assert_called_once()
                self.assertEqual(self.worker.call_args.kwargs["limit"] <= 300, short)

    def test_auto_one_peer_and_laptop_overlap_without_sharing_their_drafts(self):
        worker_ready, check_ready = threading.Event(), threading.Event()
        rendezvous = []
        progress = []

        def peer(*args, **kwargs):
            worker_ready.set()
            rendezvous.append(check_ready.wait(2))
            return {"answer": "Peer candidate"}

        def local(task, **opts):
            if not opts.get("planning") and not opts.get("final"):
                progress.append(self.team.get(self.team.running["id"])["laptop_check"])
                check_ready.set()
                rendezvous.append(worker_ready.wait(2))
            return self.local(task, **opts)

        self.worker.side_effect = peer
        self.laptop.side_effect = local
        job = self.run_lead("auto", deadline_s=120)
        self.assertEqual(rendezvous, [True, True])
        self.assertEqual(progress, ["running"])
        self.assertEqual(self.stages(), ["check", "final"])
        self.assertEqual(job["assignment_source"], "local_rules")
        self.assertEqual(job["laptop_check"], "used")
        self.assertEqual(job["answer"], FINAL)
        self.worker.assert_called_once()
        self.assertEqual(self.worker.call_args.kwargs["expected_revision"], "private-revision")
        self.assertNotIn(CHECK, self.worker.call_args.args[1])
        check, review = self.laptop.call_args_list
        self.assertEqual(TASK, check.args[0])
        self.assertTrue(check.kwargs["draft"])
        self.assertLessEqual(check.kwargs["limit"], 192)
        self.assertNotIn("Peer candidate", check.args[0])
        self.assertLess(check.kwargs["deadline"], review.kwargs["deadline"])
        self.assertLess(check.kwargs["limit"], review.kwargs["limit"])
        self.assertIn("Peer candidate", review.args[0])
        self.assertIn(CHECK, review.args[0])
        self.assertNotIn(CHECK, json.dumps(job))
        self.assertTrue(review.args[0].startswith(TASK))
        self.assertEqual(check.kwargs.get("guide", ""), review.kwargs.get("guide", ""))
        self.assertLess(
            review.args[0].index("No tool has run"), review.args[0].index("Peer candidate")
        )
        for metadata in ("private-revision", "Private PC name", "spruce"):
            self.assertNotIn(metadata, review.args[0])
        self.post.assert_not_called()

    def test_auto_protects_short_review_and_spends_time_when_available(self):
        for seconds, cap in ((60, 0), (89, 0), (90, 192), (179, 192), (180, 768), (900, 768)):
            with self.subTest(seconds=seconds):
                self.laptop.reset_mock()
                self.worker.reset_mock()
                with patch.object(agents, "time", SimpleNamespace(monotonic=lambda: 100.0)):
                    job = self.run_lead("auto", deadline_s=seconds)
                self.worker.assert_called_once()
                self.assertEqual(job["answer"], FINAL)
                self.assertEqual(self.stages(), ["check", "final"] if cap else ["final"])
                self.assertNotIn("fast", self.laptop.call_args.kwargs)
                self.assertEqual(job["laptop_check"], "used" if cap else "skipped")
                if cap:
                    opts = self.laptop.call_args_list[0].kwargs
                    self.assertEqual(opts["limit"], cap)
                    self.assertEqual(opts["reason_draft"], cap >= qwen4.MIN_REASONING_REPLY)

    def test_short_evidence_tasks_keep_an_independent_read_without_changing_access(self):
        self.peers[0]["capabilities"] = ["reasoning"]
        for seconds, tools, enabled in ((60, False, True), (44, False, False), (60, True, False)):
            with self.subTest(seconds=seconds, tools=tools):
                self.laptop.reset_mock()
                self.worker.reset_mock()
                job = self.team.start(
                    "Summarize the attached transcript and cite the sources",
                    "lead",
                    ["spruce"],
                    lead_style="auto",
                    deadline_s=seconds,
                    allow_tools=tools,
                )
                result = self.complete(job["id"])
                self.assertEqual(result["laptop_check"], "used" if enabled else "skipped")
                self.assertEqual(result["assignments"], {"spruce": "Reasoning"})
                self.worker.assert_called_once()
                self.assertNotIn(CHECK, self.worker.call_args.args[1])
                self.assertEqual(self.stages(), ["check", "final"] if enabled else ["final"])
        self.assertTrue(agent_lead.focus_order("Fix a Python log parser").startswith("C"))
        self.assertTrue(agent_lead.focus_order("Extract quotes from transcripts").startswith("S"))

    def test_auto_multiple_or_thorough_single_use_planner_then_check_and_review(self):
        for style, peers in (("auto", ("spruce", "birch")), ("thorough", ("spruce",))):
            with self.subTest(style=style):
                self.laptop.reset_mock()
                job = self.run_lead(style, peers)
                self.assertEqual(self.stages(), ["plan", "check", "final"])
                self.assertEqual(job["assignment_source"], "laptop")
                self.assertEqual(job["assignments"], dict.fromkeys(peers, "Verification"))
                self.assertEqual(job["laptop_check"], "used")
                self.assertIn(CHECK, self.laptop.call_args.args[0])
                self.assertEqual(job["answer"], FINAL)
        self.post.assert_not_called()

    def test_check_uses_time_remaining_after_planning_not_original_duration(self):
        for cost, used in ((15, True), (16, False)):
            with self.subTest(seconds=60 - cost):
                now = 100.0

                def local(task, **opts):
                    nonlocal now
                    if opts.get("planning"):
                        now += cost
                    return self.local(task, **opts)

                self.laptop.reset_mock()
                self.laptop.side_effect = local
                with patch.object(agents, "time", SimpleNamespace(monotonic=lambda: now)):
                    job = self.run_lead("thorough", deadline_s=60)
                self.assertEqual(job["answer"], FINAL)
                self.assertEqual(job.get("laptop_check") == "used", used)
                self.assertEqual("check" in self.stages(), used)
                self.assertEqual(CHECK in self.laptop.call_args.args[0], used)

    def test_independent_check_drops_partial_invalid_and_proposal_replies(self):
        for draft in (
            {"answer": CHECK, "partial": True},
            {"answer": test_agent_dispatch.PROPOSAL},
            {"answer": '{"request":"malformed-fixture"'},
            {"answer": CHECK * 400},
            agents.qwen4.ResponseLimit(),
        ):
            with self.subTest(draft=type(draft)):
                self.laptop.reset_mock()
                self.laptop.side_effect = [draft, {"answer": FINAL}]
                job = self.run_lead("auto")
                self.assertEqual(job["laptop_check"], "skipped")
                self.assertEqual(job["answer"], FINAL)
                self.assertEqual(job["requests"], [])
                final_input = self.laptop.call_args.args[0]
                self.assertIn("spruce suggestion", final_input)
                self.assertNotIn(CHECK, final_input)
                self.assertNotIn("malformed-fixture", final_input)
                self.assertNotIn("only-for-review", final_input)

    def test_draft_deadline_replaces_dead_runner_for_review_without_replaying_workers(self):
        # Let the real watchdog expire a fake process. poll() intentionally
        # lags kill() so the next call must invalidate the old socket itself.
        killed = threading.Event()
        first, second = Mock(), Mock()
        first.poll.return_value = second.poll.return_value = None
        first.kill.side_effect = killed.set
        self.assets.return_value = ()
        with (
            patch.object(
                qwen4, "gpu_snapshot", return_value={"state": "unavailable", "devices": []}
            ),
            patch.object(qwen4, "memory_snapshot", return_value={"available_gib": 48}),
            patch.object(qwen4, "server_args", return_value=[]),
            patch.object(qwen4, "_wait_ready"),
            patch.object(qwen4.subprocess, "Popen", side_effect=[first, second]) as launch,
            qwen4.ModelTurn(
                threading.Event(), context=8192, response_tokens=512, timeout=120
            ) as turn,
        ):
            addresses = []

            def local(task, **opts):
                turn._grow(8192, opts["deadline"], fit=True)
                addresses.append(turn.address)
                if opts.get("draft"):
                    turn.deadline = 0
                    self.assertTrue(killed.wait(2))
                    turn.deadline = None
                    raise StreamError("Draft timed out")
                self.assertIn("spruce suggestion", task)
                self.assertIs(turn.process, second)
                return {"answer": FINAL}

            self.laptop.side_effect = local
            job = self.run_lead("auto")
            self.assertEqual(job["answer"], FINAL, job)
            self.assertEqual(job["laptop_check"], "skipped")
            self.assertEqual(self.stages(), ["check", "final"])
            self.worker.assert_called_once()
            self.assertEqual(launch.call_count, 2)
            self.assertNotEqual(addresses[0], addresses[1])
            first.wait.assert_called_once()
            self.post.assert_not_called()

    def test_recovery_never_restarts_after_cancellation_or_memory_pressure(self):
        for event, exc in (("pressure", StreamError), ("cancel", Cancelled)):
            for during_cleanup in (False, True):
                with (
                    self.subTest(event=event, during_cleanup=during_cleanup),
                    qwen4.ModelTurn(
                        threading.Event(), context=8192, response_tokens=512, timeout=120
                    ) as turn,
                    patch.object(turn, "_runner") as launch,
                ):
                    turn.address = "old"
                    turn.window = 8192
                    turn.process = Mock()
                    turn.process.poll.return_value = -9 if during_cleanup else None
                    if during_cleanup:
                        turn.resources.callback(getattr(turn, event).set)
                    else:
                        getattr(turn, event).set()
                    with self.assertRaises(exc):
                        turn._grow(8192, 100, fit=True)
                    launch.assert_not_called()

    def test_local_role_preferences_stay_within_the_allowed_letters(self):
        choices = {"first": "CRVS", "second": "CRVS", "plain": "T"}
        for prompt, first in (
            ("Implement this function", "C"),
            ("Verify the code", "V"),
            ("Extract evidence", "S"),
            ("Find the sum", "R"),
        ):
            with self.subTest(prompt=prompt):
                codes = agent_lead.local_plan(prompt, choices)
                self.assertEqual(codes[0], first)
                self.assertNotEqual(codes[0], codes[1])
                self.assertEqual(codes[2], "T")
                self.assertEqual(agent_lead.assign(codes, choices)[1], "laptop")

    def test_bad_style_or_wrong_mode_fails_before_preflight(self):
        for style in ("", "FAST", "balanced", True, 1, [], {}):
            with self.subTest(style=style), self.assertRaises(ValueError):
                self.queue(style)
        for mode in ("solo", "delegate", "review", "parallel"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                self.team.start(TASK, mode, [] if mode == "solo" else ["spruce"], lead_style="auto")
        self.describe.assert_not_called()
        self.submit.assert_not_called()
        self.worker.assert_not_called()
        self.laptop.assert_not_called()

    def test_browser_route_passes_style_and_rejects_unknown_fields(self):
        path = "/api/agents/run"
        body = dict(mode="lead", prompt=TASK, agents=["spruce"], lead_style="fast")
        handler = Mock(path=path, agent_client=False)
        handler._keys = Handler._keys
        handler.server.app.team = self.team
        for update in ({"extra": "no"}, {"lead_style": None}, {"mode": "review"}):
            handler._body.return_value = {**body, **update}
            with self.assertRaises(ValueError):
                agents.route(handler, "POST", path)
        self.submit.assert_not_called()
        handler._body.return_value = body
        self.assertTrue(agents.route(handler, "POST", path))
        data, status = handler._json.call_args.args
        self.assertEqual(status, 202)
        self.assertEqual(self.complete(data["id"])["answer"], FINAL)
        self.assertEqual(self.stages(), ["final"])

    def test_unavailable_peer_does_not_leak_errors_or_retry(self):
        self.worker.side_effect = TimeoutError("private peer detail")
        job = self.run_lead("fast")
        self.assertEqual((job["status"], job["answer"]), ("done", FINAL))
        self.assertEqual(self.stages(), ["final"])
        self.assertEqual(self.laptop.call_args.args[0], TASK)
        self.assertNotIn("private peer detail", json.dumps(job))
        self.assertNotIn("private peer detail", self.laptop.call_args.args[0])
        self.worker.assert_called_once()
        self.assertTrue(any(row.get("error") for row in job["results"]))

    def test_auto_no_completed_peer_cannot_mark_a_check_used(self):
        self.worker.side_effect = TimeoutError("offline")
        job = self.run_lead("auto")
        self.assertEqual(self.stages(), ["check", "final"])
        self.assertEqual(job["answer"], FINAL)
        self.assertEqual(job["laptop_check"], "skipped")
        self.assertEqual(self.laptop.call_args.args[0], TASK)
        self.assertNotIn(CHECK, json.dumps(job))

    def test_only_completed_peer_drafts_contribute_to_synthesis(self):
        def peer(name, *args, **kwargs):
            if name == "birch":
                raise ValueError("sensitive error")
            return {"answer": "usable"}

        self.worker.side_effect = peer
        job = self.run_lead("auto", ("spruce", "birch"))
        self.assertEqual(job["laptop_check"], "used")
        self.assertEqual(job["answer"], FINAL)
        self.assertEqual(self.worker.call_count, 2)
        prompt = self.laptop.call_args.args[0]
        self.assertIn("usable", prompt)
        self.assertIn(CHECK, prompt)
        self.assertNotIn("sensitive error", prompt)
        self.assertNotIn("sensitive error", json.dumps(job))

    def test_workspace_proposal_stays_pending_and_never_becomes_evidence(self):
        self.worker.side_effect = None
        self.worker.return_value = {"answer": test_agent_dispatch.PROPOSAL}
        with patch.object(self.tools, "execute") as execute:
            job = self.run_lead("auto", allow_tools=True)
            execute.assert_not_called()
        self.assertEqual(job["answer"], FINAL)
        self.assertEqual(self.stages(), ["final"])
        self.assertEqual(self.worker.call_args.kwargs["limit"], 1024)
        self.assertNotIn("only-for-review", json.dumps(job["results"]))
        self.assertNotIn("only-for-review", self.laptop.call_args.args[0])
        self.assertEqual([r["status"] for r in job["requests"]], ["pending"])
        self.assertNotEqual(job.get("laptop_check"), "used")

    def test_cancellation_during_check_discards_late_text_and_no_review(self):
        key = self.queue("auto")

        def local(task, **opts):
            self.team.interrupt(key)
            return {"answer": "late local response"}

        self.laptop.side_effect = local
        job = self.complete(key)
        self.assertEqual(job["status"], "cancelled")
        self.assertEqual(job["answer"], "")
        self.assertNotIn("late local response", json.dumps(job))
        self.assertEqual(self.stages(), ["check"])
        self.assertNotEqual(job.get("laptop_check"), "used")
        self.assertEqual(job["requests"], [])
        self.assertIsNone(self.team.running)
        self.post.assert_not_called()

    def test_external_modes_keep_consent_and_own_planner(self):
        with self.assertRaises(ValueError):
            self.start(lead_style="fast")
        self.post.assert_not_called()
        job = self.complete(self.start())
        self.assertEqual(job["assignment_source"], "openai")
        self.assertEqual(job["answer"], self.final)
        self.assertEqual(len(self.calls), 2)
        self.laptop.assert_called_once()
        base = dict(
            provider="claude",
            prompt=TASK,
            agents=["spruce"],
            cloud_peers={"spruce": "private-revision"},
        )
        ticket = self.team.subscription(dict(base, action="prepare"))["ticket"]
        body = dict(base, mode="subscription", ticket=ticket, role_codes="RC", cloud_consent=True)
        with self.assertRaises(ValueError):
            self.team.start(**body, lead_style="auto")
        manual = self.complete(self.team.start(**body)["id"])
        self.assertEqual(manual["assignment_source"], "claude")
        self.assertIn("review_packet", manual)
        self.assertEqual(self.laptop.call_count, 2)
        self.assertEqual(len(self.calls), 2)
