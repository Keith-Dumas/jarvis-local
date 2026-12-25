"""Synthetic agent tasks. No SSH, phone, model, or user data is accessed."""

import json
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_release

from jarvis import agent_nodes, agent_requests, agents

PROPOSAL = r""" {
  "\u0072equest" : {
    "arguments": {"path":"only-for-review.txt"},
    "name": "read_file"
  }
} """


class DispatchTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        app = SimpleNamespace(
            agent=self.agent,
            token="browser-token",
            agent_token="client-token",
            active=False,
            loading=False,
            learning=Mock(),
            lock=threading.Lock(),
            executor=Mock(),
        )
        self.team = agents.Team(app)
        self.addCleanup(self.team.stop)
        self.registry = self.team.registry
        self.registry.root.mkdir(mode=0o700)
        self.add_peer("cedar")
        self.add_peer("spruce")
        self.replies = {"cedar": "Peer answer", "spruce": "Second answer"}
        self.local = ["Draft", "Combined"]
        self.sent = []
        self.prompts = []
        self.guides = []
        self.exchange = self.enterContext(
            patch.object(agent_nodes, "exchange", side_effect=self.respond)
        )
        self.phone = self.enterContext(
            patch.object(
                agents.phone_agent,
                "describe",
                return_value=dict(id="iphone", kind="phone", enabled=True, online=True, busy=False),
            )
        )
        self.phone_ask = self.enterContext(
            patch.object(agents.phone_agent, "ask", return_value=dict(answer="Mobile answer"))
        )
        self.enterContext(patch.object(agents, "coordinator", self.coordinator))
        for owner, field in [
            (agents.qwen4, "assets"),
            (agents.coder, "assets"),
            (agents.coder, "download_status"),
            (self.tools, "execute"),
        ]:
            self.enterContext(patch.object(owner, field, side_effect=AssertionError))

    def add_peer(self, name):
        (self.registry.root / f"{name}.key").touch(mode=0o600)
        agent_nodes.save(
            self.registry.root,
            dict(
                id=name,
                label=name,
                target="fixture@192.168.0.1",
                enabled=True,
                profile="nine",
                expires=int(time.time()) + 300,
            ),
        )

    def respond(self, root, item, request, cancel, timeout):
        name = item["id"]
        self.sent.append((name, request["type"]))
        if request["type"] == "health":
            return (
                dict(
                    version=1,
                    profile="nine",
                    model=agent_nodes.PROFILES["nine"],
                    capabilities=["review"],
                    expires=item["expires"],
                ),
                0,
                0,
            )
        return dict(answer=self.replies[name]), 0, 0

    @contextmanager
    def coordinator(self, app, job, cancel):
        def ask(prompt, *, planning=False, **budget):
            self.prompts.append(prompt)
            self.guides.append(budget.get("guide", ""))
            if len(self.prompts) == 2:
                self.during_synthesis = self.team.get(
                    job, self.team.jobs.get(True) is self.team.running
                )
            return dict(answer=self.local[len(self.prompts) - 1])

        yield ask

    def task(
        self, mode="delegate", peers=("cedar",), tools=False, client=False, prompt="Synthetic task"
    ):
        job = self.team.start(prompt, mode, list(peers), tools, client=client)
        # Dispatch after start releases the job lock, as the real executor does.
        fn, *args = self.team.app.executor.submit.call_args.args
        fn(*args)
        return self.team.get(job["id"], client)

    def test_peer_sees_only_its_permitted_examples_and_coordinator_sees_no_proposal(self):
        config = self.settings.home / "agent-tools.json"
        config.touch(mode=0o600)
        config.write_text('{"agents":{"cedar":["write_file"],"spruce":["read_file"]}}')
        prompt = "Build a small original block game in Rust"
        args = {"path": "demo.rs", "content": 'fn main() { println!("blocks"); }\n'}
        self.replies["cedar"] = json.dumps({"request": {"name": "write_file", "arguments": args}})
        with patch.object(self.registry, "ask", wraps=self.registry.ask) as ask:
            result = self.task("parallel", ["cedar", "spruce"], tools=True, prompt=prompt)
        by_name = {c.args[0]: c.args[1] for c in ask.call_args_list}
        self.assertIn("write_file", by_name["cedar"])
        self.assertNotIn("read_file", by_name["cedar"])
        self.assertIn("complete source file", by_name["cedar"])
        self.assertNotIn("write_file", by_name["spruce"])
        self.assertIn("read_file", by_name["spruce"])
        self.assertTrue(
            all("list_files" not in text and prompt in text for text in by_name.values())
        )
        self.assertIn("runnable source", self.guides[0])
        self.assertIn("later approval", self.guides[-1])
        self.assertNotIn("demo.rs", str(self.prompts))
        self.assertEqual(result["stage"], "Workspace request received")
        self.assertEqual(result["requests"][0]["arguments"], args)
        self.assertEqual(result["requests"][0]["status"], "pending")
        self.assertFalse((self.workspace / args["path"]).exists())

    def test_disabled_actions_and_app_customization_do_not_offer_execution(self):
        prompt = "Make a new area in JARVIS where I can customise its colours."
        self.local = ["V", "Preview the controls"]
        with patch.object(self.registry, "ask", wraps=self.registry.ask) as ask:
            result = self.task("lead", prompt=prompt)
        self.assertEqual(result["requests"], [])
        for text in (ask.call_args.args[1], self.guides[-1]):
            self.assertIn("Appearance in the sidebar", text)
            self.assertIn("Settings → Customize JARVIS", text)
            self.assertIn("cannot modify", text)
            self.assertNotIn("write_file", text)
        with patch.object(self.registry, "ask", wraps=self.registry.ask) as ask:
            self.task(prompt="What tools can you use?")
        self.assertIn("Workspace requests are off", ask.call_args.args[1])
        self.assertNotIn("write_file", ask.call_args.args[1])

    def test_laptop_knows_what_each_agent_can_request_without_receiving_file_data(self):
        config = self.settings.home / "agent-tools.json"
        config.touch(mode=0o600)
        config.write_text('{"agents":{"cedar":["read_file"],"spruce":["list_files"]}}')
        self.local = ["VV", "No tools have run"]
        self.replies["cedar"] = PROPOSAL
        with patch.object(self.registry, "ask", wraps=self.registry.ask) as ask:
            result = self.task(
                "lead", ["cedar", "spruce"], tools=True, prompt="Which tools do you have?"
            )
        self.assertEqual(ask.call_count, 2)
        for call in ask.call_args_list:
            self.assertIn("one edge case", call.args[1])
        guide = self.guides[-1]
        self.assertIn("Worker 1 (Verification) can only propose: read_file", guide)
        self.assertIn("Worker 2 (Verification) can only propose: list_files", guide)
        self.assertIn("No tool has run", guide)
        self.assertNotIn("write_file", guide)
        self.assertNotIn("only-for-review", str(self.prompts + self.guides))
        self.assertNotIn(self.replies["spruce"], guide)
        self.assertEqual(
            result["lead_checks"],
            dict(
                selected=2,
                usable=1,
                proposals=1,
                invalid_format=0,
                workspace=True,
                output_format="",
                final_format="unchecked",
                rechecked=0,
            ),
        )
        self.assertEqual(result["requests"][0]["status"], "pending")
        self.tools.execute.assert_not_called()

    def test_workspace_tools_in_browser_roster_only(self):
        config = self.settings.home / "agent-tools.json"
        config.touch(mode=0o600)
        config.write_text('{"agents":{"cedar":["read_file"],"spruce":[]}}')
        with (
            patch.object(agents.qwen4, "assets", return_value=True),
            patch.object(agents.coder, "assets", return_value=False),
            patch.object(agents.coder, "download_status", return_value={}),
        ):
            rows = {row["id"]: row for row in self.team.status()["agents"]}
            self.assertEqual(rows["cedar"]["workspace_tools"], ["read_file"])
            self.assertEqual(rows["spruce"]["workspace_tools"], [])
            self.assertNotIn("workspace_tools", rows["local"])
            self.assertNotIn("workspace_tools", str(self.team.status(client=True)))

    def test_lead_excludes_format_mismatches_and_flags_invalid_final_without_retry(self):
        prompt = "Return only a JSON array of the first three primes."
        self.local = ["VV", "[2,3,5]"]
        self.replies = {"cedar": "bad answer", "spruce": "[2,3,5]"}
        result = self.task("lead", ["cedar", "spruce"], prompt=prompt)
        checks = result["lead_checks"]
        self.assertEqual(checks["invalid_format"], 1)
        self.assertEqual(checks["usable"], 1)
        self.assertEqual(checks["final_format"], "passed")
        self.assertNotIn("bad answer", self.prompts[-1])
        self.assertIn("[2,3,5]", self.prompts[-1])
        self.prompts.clear()
        self.local = ["V", "not JSON"]
        result = self.task("lead", prompt=prompt)
        self.assertEqual(result["lead_checks"]["final_format"], "failed")
        self.assertIn("format did not match", result["stage"])
        self.assertEqual(len(self.prompts), 2)
        self.assertEqual(self.prompts[-1], prompt)

    def test_even_a_complete_request_can_be_blocked_by_local_policy(self):
        self.replies["cedar"] = PROPOSAL
        config = self.settings.home / "agent-tools.json"
        config.touch(mode=0o600)
        config.write_text('{"allowed":[]}')
        with patch.object(self.registry, "ask", wraps=self.registry.ask) as ask:
            result = self.task(tools=True)
        self.assertIn("No workspace operations", ask.call_args.args[1])
        self.assertNotIn("read_file", ask.call_args.args[1])
        self.assertEqual(result["stage"], "Workspace request blocked by local policy")
        self.assertEqual(result["requests"][0]["status"], "blocked")
        self.assertFalse(result["answer"])

    def test_internal_appearance_and_other_panels_preserve_their_protocol(self):
        from jarvis import customize_web

        self.team.app.approvals = SimpleNamespace(lock=threading.Lock(), pending={})
        revision = self.registry.describe(["cedar"])[0]["revision"]
        # The second internal task exercises the side-panel marker even with
        # no explicit format constraint in the text.
        for task, mode, peers in (
            (customize_web._INSTRUCTION + '"compact theme"', "solo", {}),
            ("Create a new JARVIS theme", "parallel", {"cedar": revision}),
        ):
            self.guides.clear()
            self.prompts.clear()
            with (
                self.subTest(mode=mode),
                patch.object(self.registry, "ask", wraps=self.registry.ask) as ask,
                patch.object(agents.agent_lead, "task_guide", side_effect=AssertionError),
            ):
                job = self.team.start(task, mode, list(peers), checked_pcs=peers)
                fn, *args = self.team.app.executor.submit.call_args.args
                fn(*args)
                state = self.team.get(job["id"])
                self.assertEqual(state["status"], "done")
                self.assertNotIn("_side_panel", state)
                self.assertTrue(self.guides)
                self.assertFalse(any(self.guides))
                self.assertEqual(self.prompts[0], task)
                if peers:
                    self.assertEqual(ask.call_args.args[1], task)
                else:
                    ask.assert_not_called()

    def test_laptop_assigns_selected_roles_and_checks_untrusted_answers(self):
        self.local = ["VV", "Checked on the laptop"]
        self.replies["cedar"] = "Untrusted suggestion"
        state = self.task("lead", ["cedar", "spruce"])
        self.assertEqual(state["status"], "done")
        self.assertEqual(state["answer"], self.local[1])
        self.assertEqual(state["assignment_source"], "laptop")
        self.assertEqual(state["assignments"], {"cedar": "Verification", "spruce": "Verification"})
        self.assertTrue(state["results"][0]["planning"])
        self.assertEqual(state["results"][-1]["agent"], "synthesis")
        self.assertIn("Untrusted suggestion", self.prompts[1])
        self.assertIn("Second answer", self.prompts[1])
        self.assertIn("Synthetic task", self.prompts[1])
        self.assertNotIn("Untrusted suggestion", self.prompts[0])
        self.phone_ask.assert_not_called()
        self.assertEqual(sorted(n for n, t in self.sent if t == "ask"), ["cedar", "spruce"])

    def test_planner_cannot_inject_extra_instructions_or_approve_a_tool(self):
        self.local = [PROPOSAL, "Safe answer"]
        self.replies["cedar"] = PROPOSAL
        with patch.object(self.registry, "ask", wraps=self.registry.ask) as call:
            state = self.task("lead", tools=True)
        self.assertEqual(state["assignment_source"], "capabilities")
        self.assertNotIn("only-for-review", call.call_args.args[1])
        self.assertNotIn("only-for-review", json.dumps(state["results"]))
        self.assertNotIn("only-for-review", self.prompts[1])
        self.assertEqual(state["requests"][0]["status"], "pending")
        self.assertEqual(self.prompts[-1], "Synthetic task")
        self.assertEqual(call.call_count, 1)
        self.assertEqual(call.call_args.kwargs["limit"], 1024)

    def test_lead_bound_to_original_registration_and_no_replay(self):
        self.local = ["V", "Fallback"]
        task = self.team.start("Synthetic task", "lead", ["cedar"], False)
        fn, *args = self.team.app.executor.submit.call_args.args
        path = self.registry.root / "cedar.key"
        path.write_text("changed")
        fn(*args)
        result = self.team.get(task["id"])
        self.assertEqual(result["answer"], "Fallback")
        self.assertIn("no completed peer", result["stage"])
        self.assertEqual(self.sent, [("cedar", "health")])
        self.assertEqual(self.prompts[1], "Synthetic task")

    def test_lead_cancellation_before_any_transmission(self):
        @contextmanager
        def cancel_plan(app, key, cancel):
            def ask(task, *, planning, deadline):
                self.assertTrue(planning)
                cancel.set()
                return dict(answer="V")

            yield ask

        with patch.object(agents, "coordinator", cancel_plan):
            self.assertEqual(self.task("lead")["status"], "cancelled")
        self.assertEqual(self.sent, [("cedar", "health")])

    def test_lead_requires_a_peer_and_respects_scoped_permissions(self):
        with self.assertRaises(ValueError):
            self.task("lead", [])
        with self.assertRaises(ValueError):
            self.task("lead", ["cedar"], tools=True, client=True)
        self.local = ["V", "Checked"]
        with patch.object(self.registry, "ask", wraps=self.registry.ask) as call:
            result = self.task("lead", client=True)
        self.assertEqual(result["answer"], "Checked")
        self.assertFalse(result["requests"])
        self.assertEqual(call.call_args.kwargs["limit"], agent_nodes.LEGACY_DRAFT_TOKENS)
        self.assertNotIn("spruce", str(self.sent))

    def test_browser_progress_shows_only_actual_stages_and_stays_out_of_client(self):
        state = self.task("review")
        self.assertEqual(
            {r["agent"]: r["phase"] for r in self.during_synthesis["participants"]},
            {"local": "finished", "cedar": "finished", "synthesis": "working"},
        )
        self.assertNotIn("participants", state)
        key = self.team.start("Synthetic task", "solo", [], client=True)["id"]
        self.assertNotIn("participants", self.team.get(key, client=True))

    def test_deadline_validation_and_expired_queue_never_starts_work(self):
        for limit in (9, -1, 14401, 0.5, None, True, "30"):
            with self.assertRaises(ValueError):
                self.team.start("Test", "solo", [], deadline_s=limit)
        task = self.team.start("Example", "delegate", ["cedar"], deadline_s=60)
        job = self.team.get(task["id"])
        self.assertEqual(job["deadline_s"], 60)
        self.assertEqual(job["participants"], [dict(agent="cedar", phase="queued")])
        self.assertIn("remaining_s", job)
        self.team.running["_end"] = time.monotonic() - 1
        fn, *args = self.team.app.executor.submit.call_args.args
        fn(*args)
        job = self.team.get(task["id"])
        self.assertEqual(job["stage"], "Time limit reached")
        self.assertEqual(job["status"], "cancelled")
        self.assertEqual(self.sent, [("cedar", "health")])
        self.assertFalse(job["requests"])
        self.assertIsNone(self.team.running)

    def test_deadline_cannot_publish_late_proposal_or_cancel_next_job(self):
        def too_late(*args, **kwargs):
            self.team.running["_end"] = 0
            return {"answer": PROPOSAL}

        with patch.object(self.registry, "ask", side_effect=too_late):
            result = self.task(tools=True)
        self.assertEqual(result["status"], "cancelled")
        self.assertFalse(result["requests"])
        self.assertFalse(result["results"])
        self.assertEqual(self.task()["answer"], "Peer answer")

    def test_watchdog_drops_late_reply_but_keeps_earlier_results(self):
        # Fire the watchdog during peer inference, after the draft completed.
        with patch.object(agents.threading, "Timer") as timer:

            def after_timeout(name, prompt, cancel, *, expected_revision, limit):
                timer.call_args.args[1]()
                return {"answer": "Too late"}

            with patch.object(self.registry, "ask", side_effect=after_timeout):
                job = self.task("review")
        timer.return_value.start.assert_called_once()
        timer.return_value.cancel.assert_called_once()
        self.assertEqual(job["stage"], "Time limit reached")
        self.assertEqual(job["status"], "cancelled")
        self.assertEqual([r["answer"] for r in job["results"]], ["Draft"])
        self.assertFalse(job["answer"])
        self.assertFalse(job["requests"])
        self.assertEqual(len(self.prompts), 1)

    def test_manual_stop_cannot_publish_a_late_worker_error(self):
        def stopped(name, prompt, cancel, *, expected_revision, limit):
            self.team.interrupt(self.team.running["id"])
            raise ValueError("Connection closed")

        with patch.object(self.registry, "ask", side_effect=stopped):
            job = self.task()
        self.assertEqual(job["status"], "cancelled")
        self.assertEqual(job["stage"], "Stopped")
        self.assertFalse(job["results"])

    def test_waiter_wakes_on_completion_and_is_scoped(self):
        job = self.team.start("Example", "delegate", ["cedar"], client=True)
        key = job["id"]
        with self.assertRaisesRegex(ValueError, "Unknown"):
            self.team.wait(key)
        results = []
        thread = threading.Thread(target=lambda: results.append(self.team.wait(key, True)))
        thread.start()
        self.addCleanup(thread.join, 2)
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline and True not in self.team.waiting:
            time.sleep(0.001)
        self.assertIn(True, self.team.waiting)
        self.assertEqual(self.team.wait(key, True)["status"], "running")
        fn, *args = self.team.app.executor.submit.call_args.args
        fn(*args)
        thread.join(0.6)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0]["status"], "done")
        self.assertFalse(self.team.waiting)
        self.assertNotIn("_finished", results[0])

    def test_wait_elides_only_unchanged_running_results_for_matching_job(self):
        key = self.team.start("Example", "parallel", ["cedar"])["id"]
        row = dict(agent="cedar", answer="Synthetic " * 4000)
        self.team.running["results"].append(row)
        self.team.waiting.add(False)
        with self.assertRaisesRegex(ValueError, "Unknown"):
            self.team.wait(key, True, known=1)
        with self.assertRaisesRegex(ValueError, "Unknown"):
            self.team.wait("wrong", known=1)
        update = self.team.wait(key, known=1)
        self.assertTrue(update["results_unchanged"])
        self.assertNotIn("results", update)
        self.assertEqual(self.team.wait(key)["results"], [row])
        self.assertEqual(self.team.wait(key, known=2)["results"], [row])
        self.team.running["results"].append(dict(agent="local", answer="Another"))
        self.assertEqual(len(self.team.wait(key, known=1)["results"]), 2)
        for status in ("done", "cancelled", "error"):
            self.team.running["status"] = status
            full = self.team.wait(key, known=2)
            self.assertEqual(len(full["results"]), 2)
            self.assertNotIn("results_unchanged", full)

    def test_rejected_submit_does_not_leave_team_permanently_busy(self):
        self.team.app.executor.submit.side_effect = RuntimeError("executor shutdown")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.team.start("Example", "delegate", ["cedar"])
        self.assertIsNone(self.team.running)
        self.team.app.executor.submit.side_effect = None
        self.assertEqual(self.task()["status"], "done")

    def test_rejected_submit_keeps_prior_result_and_ignores_orphan_queue_entry(self):
        previous = self.task()
        submit = self.team.app.executor.submit
        submit.side_effect = OSError("thread unavailable after queueing")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.team.start("Will not run", "delegate", ["cedar"])
        stale, *old_args = submit.call_args.args
        self.assertEqual(self.team.get(previous["id"])["answer"], previous["answer"])
        self.assertIsNone(self.team.running)
        submit.side_effect = None
        new = self.team.start("Ready", "delegate", ["spruce"])
        run, *args = submit.call_args.args
        self.sent.clear()
        stale(*old_args)
        self.assertFalse(self.sent)
        self.assertEqual(self.team.running["id"], new["id"])
        run(*args)
        self.assertEqual(self.team.get(new["id"])["answer"], "Second answer")

    def test_worker_counts_are_bounded(self):
        self.registry.describe(["cedar"])
        for generated, inputs, expected in [
            (12, 123, True),
            (1025, 8193, False),
            (True, False, False),
            (-1, 0, False),
        ]:
            self.exchange.side_effect = None
            self.exchange.return_value = (
                dict(answer="OK", tokens=generated, prompt_tokens=inputs),
                1,
                2,
            )
            row = self.registry.ask("cedar", "Example", threading.Event())
            self.assertEqual(row.get("generated_tokens"), generated if expected else None)
            self.assertEqual(row.get("prompt_tokens"), inputs if expected else None)

    def test_laptop_and_selected_pc_never_probe_unselected_devices(self):
        self.assertEqual(self.task("solo", ())["answer"], "Draft")
        self.exchange.assert_not_called()
        self.assertEqual(self.task(client=True)["answer"], "Peer answer")
        self.assertEqual(self.sent, [("cedar", "health"), ("cedar", "ask")])
        self.phone.assert_not_called()
        self.phone_ask.assert_not_called()

    def test_phone_does_not_touch_ssh_roster_and_busy_phone_fails_closed(self):
        with patch.object(self.registry, "describe", side_effect=AssertionError):
            self.phone.return_value["busy"] = True
            with self.assertRaises(ValueError):
                self.task(peers=["iphone"])
            self.phone_ask.assert_not_called()
            self.phone.return_value["busy"] = False
            self.assertEqual(self.task(peers=["iphone"])["answer"], "Mobile answer")
        self.exchange.assert_not_called()

    def test_unselectable_ids_cannot_bypass_registration_cap_or_pause(self):
        for i in range(agent_nodes.MAX_WORKERS - 1):
            self.add_peer(f"zulu{i}")
        self.registry.configure("cedar", False)
        for peer in ("cedar", "local", "missing", f"zulu{agent_nodes.MAX_WORKERS - 2}"):
            with self.subTest(peer=peer), self.assertRaises(ValueError):
                self.task(peers=[peer])
        self.exchange.assert_not_called()
        self.phone.assert_not_called()

    def test_proposal_reaches_browser_only_after_synthesis(self):
        self.replies["cedar"] = PROPOSAL
        result = self.task("parallel", ["cedar", "spruce"], tools=True)
        self.assertEqual(result["answer"], "Combined")
        self.assertIn("Second answer", self.prompts[1])
        self.assertNotIn("only-for-review", self.prompts[1])
        self.assertNotIn("only-for-review", json.dumps(self.during_synthesis))
        self.assertEqual(self.during_synthesis["requests"], [])
        self.assertNotIn("only-for-review", json.dumps(result["results"]))
        (ticket,) = result["requests"]
        self.assertEqual(ticket["status"], "pending")
        self.assertEqual(ticket["arguments"], {"path": "only-for-review.txt"})
        self.assertEqual(self.team.decision(result["id"], ticket["id"], False)["status"], "denied")

    def test_delegate_never_passes_proposals_off_as_answers(self):
        self.replies["cedar"] = PROPOSAL
        for client in (True, False):
            result = self.task(client=client)
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["requests"], [])
            self.assertNotIn("only-for-review", json.dumps(result))
        result = self.task(tools=True)
        self.assertEqual(result["status"], "done")
        self.assertFalse(result["answer"])
        self.assertEqual(len(result["requests"]), 1)
        self.assertNotIn("only-for-review", json.dumps(result["results"]))

    def test_embedded_or_invalid_proposals_never_become_candidates(self):
        for text in (
            '{"answer":"hello",' + PROPOSAL.split("{", 1)[1],
            '{"request":null,' + PROPOSAL.split("{", 1)[1],
            '{"nested":' + PROPOSAL + "}",
            "[" + PROPOSAL + "]",
            "See this example\n" + PROPOSAL,
            "~~~json\n" + PROPOSAL + "\n~~~",
            PROPOSAL + " trailing",
            PROPOSAL.rstrip()[:-1],
            PROPOSAL.replace("read_file", "delete_file"),
            '{"request":null}',
        ):
            with self.subTest(text=text):
                self.replies["cedar"] = text
                self.prompts.clear()
                result = self.task("review", tools=True)
                self.assertEqual(result["answer"], "Draft")
                self.assertEqual(result["requests"], [])
                self.assertNotIn("only-for-review", json.dumps(result))
                self.assertEqual(self.prompts, ["Synthetic task"])
        self.assertNotIn("only-for-review", json.dumps(self.db.recent_audit()))

    def test_coordinator_cannot_use_review_or_synthesis_to_propose_actions(self):
        self.local = [PROPOSAL]
        self.assertEqual(self.task("review", tools=True)["status"], "error")
        self.assertEqual(self.sent, [("cedar", "health")])
        self.prompts.clear()
        self.local = ["Draft", PROPOSAL]
        result = self.task("parallel", tools=True)
        self.assertEqual(result["answer"], "Draft")
        self.assertEqual(result["requests"], [])
        self.assertNotIn("only-for-review", json.dumps(result))

    def test_ordinary_json_and_discussion_remain_eligible(self):
        for reply in (
            '{"answer":"request received"}',
            "Check the request body.",
            "if (a) { b(); }",
        ):
            self.assertIsNone(agent_requests.parse_proposal(reply))
            self.replies["cedar"] = reply
            self.assertEqual(self.task()["answer"], reply)
