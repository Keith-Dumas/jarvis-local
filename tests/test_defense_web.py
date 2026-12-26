"""Browser-only incident response. All model, host and network operations are simulated."""

import fcntl
import json
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_cloud_team

from jarvis import agents, bounty_cases, defense_network, defense_signals, protection_store


class SecurityRoutes(test_cloud_team.TeamFixture):
    def setUp(self):
        super().setUp()
        self.center = self.app.defense
        self.audit = self.root / "security" / "actions.jsonl"
        self.collect = self.enterContext(
            patch.object(
                defense_signals,
                "collect",
                return_value={
                    "ssh_failed": 9,
                    "ssh_accepted": None,
                    "tcp_current": 15,
                    "login_sessions": "PRIVATE_LOGIN",
                    "extra": "PRIVATE_HOST",
                    "cpu_pct": True,
                    "ram_pct": -1,
                },
            )
        )
        self.net = self.enterContext(
            patch.object(defense_network, "status", return_value=dict(enabled=True, permitted=True))
        )
        self.switch = self.enterContext(patch.object(defense_network, "set_enabled"))
        self.subscribe = self.enterContext(patch.object(agents.subscription_lead, "check"))
        self.serve()

    def tearDown(self):
        # Even the availability checks must avoid the phone, other PCs and subscriptions.
        for call in (
            self.worker,
            self.phone,
            self.post,
            self.describe,
            agents.phone_agent.describe,
            self.subscribe,
        ):
            call.assert_not_called()
        super().tearDown()

    def api(self, op="", body=None, expected=200):
        code, raw, _ = self.request("/api/defense" + ("/" + op if op else ""), body)
        self.assertEqual(code, expected, raw[:160])
        return json.loads(raw)

    def emergency(self, scenario="device"):
        return self.api("emergency", {"scenario": scenario})

    def ticket(self, action):
        return dict(self.api("prepare", {"action": action}), confirmed=True)

    def log(self):
        return [json.loads(line) for line in self.audit.read_text().splitlines()]

    def prompt(self):
        _, _, prompt, mode, peers, tools, _, guest_prompts = self.submit.call_args.args
        self.assertIsNone(guest_prompts)
        self.assertEqual((mode, peers, tools), ("solo", [], False))
        return prompt

    def test_routes_require_private_browser_and_exact_path(self):
        for part, data in [
            ("", None),
            ("/archive", None),
            ("/emergency", dict(scenario="device")),
            ("/page", dict(html="<h1>Example</h1>")),
            ("/explain", dict(sample="sample")),
            ("/prepare", dict(action="network.off")),
            ("/confirm", dict(action="network.off", ticket="stale", confirmed=True)),
            ("/cancel", dict(id="job")),
            ("/result", dict(id="job")),
        ]:
            path = "/api/defense" + part
            for headers in (
                {"Authorization": ""},
                {"Authorization": "Bearer " + self.app.agent_token},
                {"Origin": "https://example.invalid"},
            ):
                self.assertEqual(self.request(path, data, headers)[0], 403, part)
            self.assertEqual(self.request(path + "?query=1", data)[0], 403, part)
        self.api("unknown", {}, 400)
        self.api("emergency", None, 400)
        self.collect.assert_not_called()
        self.net.assert_not_called()
        self.submit.assert_not_called()
        self.switch.assert_not_called()
        self.assertFalse(self.audit.exists())

    def test_arbitrary_controls_and_inputs_rejected_before_dispatch(self):
        for action in ("shutdown", "network.restart", "network.off ", "ai.stop", [], False):
            self.api("prepare", dict(action=action), 400)
        for scenario in ("page", "other", None, True, {"name": "device"}, "x" * 513):
            self.api("emergency", dict(scenario=scenario), 400)
        for op, fields in [
            ("page", dict(url="https://example.invalid")),
            ("emergency", dict(scenario="account", prompt="override")),
            ("emergency", dict(scenario="files", worker="other")),
            ("prepare", dict(action="network.off", target="other")),
            ("confirm", dict(action="ai.pause", confirmed=True)),
        ]:
            self.api(op, fields, 400)
        self.net.assert_not_called()
        self.collect.assert_not_called()
        self.submit.assert_not_called()
        self.switch.assert_not_called()

    def test_counts_only_local_prompt_shared_short_sample_and_delta(self):
        before = self.api()
        self.assertEqual(
            before["signals"],
            dict(
                ssh_failed=9,
                ssh_accepted=None,
                login_sessions=None,
                tcp_current=15,
                cpu_pct=None,
                ram_pct=None,
            ),
        )
        self.assertNotIn("PRIVATE", json.dumps(before))
        self.assertFalse(before["changes"])
        self.submit.assert_not_called()
        task = self.emergency("control")
        self.assertEqual(task["status"], "running")
        self.assertEqual(task["snapshot"]["signals"], before["signals"])
        self.collect.assert_called_once()
        self.net.assert_called_once()
        prompt = self.prompt()
        self.assertNotIn("PRIVATE", prompt)
        self.assertEqual(
            json.loads(prompt.splitlines()[-1]),
            {
                **before["signals"],
                "active_approvals": 0,
                "networking_enabled": True,
                "remote_ai_paused": False,
            },
        )
        self.center.sampled_at -= 5
        self.collect.return_value.update(ssh_failed=9, ssh_accepted=2, tcp_current=7, ram_pct=2**63)
        after = self.api()
        self.assertEqual(after["changes"], {"tcp_current": -8})
        self.assertIsNone(after["signals"]["ram_pct"])
        self.assertEqual(self.collect.call_count, 2)
        self.switch.assert_not_called()

    def test_simultaneous_presses_share_one_job_and_cancel_only_that_job(self):
        barrier = threading.Barrier(4)

        def press(_):
            barrier.wait(timeout=3)
            return self.emergency("files")

        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(press, range(4)))
        key = replies[0]["id"]
        self.assertTrue(key)
        self.assertTrue(all(x["id"] == key and x["status"] == "running" for x in replies))
        self.assertEqual(self.emergency("account")["status"], "busy")
        self.submit.assert_called_once()
        self.collect.assert_called_once()
        self.api("cancel", dict(id="unrelated"), 400)
        self.assertFalse(self.team.cancel.is_set())
        self.assertEqual(self.api("cancel", dict(id=key)), {"ok": True})
        self.assertTrue(self.team.cancel.is_set())
        self.assertEqual(self.complete(key)["status"], "cancelled")
        self.assertEqual(self.api("result", dict(id=key)), dict(status="cancelled", answer=""))
        self.laptop.assert_not_called()
        self.assertNotEqual(self.emergency()["id"], key)
        self.api("result", dict(id=key), 400)
        self.api("cancel", dict(id=key), 400)
        self.assertFalse(self.team.cancel.is_set())

    def test_chat_load_and_pending_workspace_proposals_are_preserved(self):
        for attr in ("active", "loading"):
            with patch.object(self.app, attr, "busy"):
                response = self.emergency()
                self.assertEqual(response["status"], "busy")
                self.assertTrue(response["snapshot"]["chat_busy"])
                self.assertIsNone(response["id"])
        previous = {"id": "other", "status": "done"}
        self.team.jobs[False] = previous
        with patch.object(self.team.requests, "list", return_value=[{"status": "pending"}]):
            self.assertEqual(self.emergency()["status"], "pending")
            self.assertIs(self.team.jobs[False], previous)
        self.submit.assert_not_called()

    def test_broker_approvals_block_both_assessments_without_disclosing_details(self):
        page = self.api("page", dict(html="<p>Demo</p>"))
        pending = {"PRIVATE_REQUEST": object()}
        with patch.object(self.app.approvals, "pending", pending):
            for active in (None, "chat"):
                with patch.object(self.app, "active", active):
                    result = self.emergency("account")
                    self.assertEqual(result["status"], "pending")
                    self.assertIsNone(result["id"])
                    self.assertEqual(result["snapshot"]["approvals"], 1)
                    self.assertNotIn("PRIVATE_REQUEST", json.dumps(result))
                    explain = self.api("explain", dict(sample=page["sample"]))
                    self.assertEqual(explain["status"], "pending")
                    self.assertEqual(list(pending), ["PRIVATE_REQUEST"])
        self.submit.assert_not_called()

    def test_manual_review_survives_an_emergency_request(self):
        previous = {"id": "example", "status": "done", "review_packet": "fixture"}
        self.team.jobs[False] = previous
        self.assertEqual(self.emergency()["status"], "pending")
        self.assertIs(self.team.jobs[False], previous)
        self.submit.assert_not_called()

    def test_action_audit_waits_for_short_monitor_write_and_fails_closed_if_stuck(self):
        with bounty_cases._directory(self.audit.parent, create=True) as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(
                protection_store.time,
                "sleep",
                side_effect=lambda _: fcntl.flock(held, fcntl.LOCK_UN),
            ) as wait:
                self.assertTrue(self.center.log.record("emergency", "requested"))
            wait.assert_called_once()
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(protection_store.time, "sleep") as wait:
                self.assertFalse(self.center.log.record("emergency", "failed"))
            self.assertLess(sum(c.args[0] for c in wait.call_args_list), 0.2)
        self.assertEqual(len(self.log()), 1)
        self.switch.assert_not_called()

    def test_one_local_review_per_current_page_and_no_raw_input_in_audit(self):
        html = '<h1>PRIVATE_TITLE</h1><img src="https://example.invalid/PRIVATE_PATH"><input>'
        html += "<script>PRIVATE_SCRIPT</script>"
        self.api("page", {"html": []}, 400)
        self.api("page", {"html": "x" * 524289}, 400)
        old = self.api("page", dict(html=html))
        page = self.api("page", dict(html=html))
        self.assertEqual(set(page), {"sample", "issues"})
        self.assertNotIn("PRIVATE", json.dumps(page))
        self.assertEqual(page["issues"]["missing_alt"], 1)
        self.assertEqual(page["issues"]["missing_labels"], 1)
        self.assertTrue(all(type(x) is int for x in page["issues"].values()))
        self.api("explain", dict(sample=old["sample"]), 400)
        self.submit.assert_not_called()
        request = dict(sample=page["sample"])
        job = self.api("explain", request)
        self.assertEqual(self.api("explain", request)["id"], job["id"])
        self.submit.assert_called_once()
        prompt = self.prompt()
        self.assertEqual(json.loads(prompt.splitlines()[-1]), page["issues"])
        self.assertNotIn("PRIVATE", prompt)
        self.assertNotIn(page["sample"], prompt)
        self.laptop.return_value = dict(answer="PRIVATE_ANSWER" + "x" * 7000)
        self.complete(job["id"])
        for _ in range(2):
            result = self.api("result", dict(id=job["id"]))
            self.assertEqual(result["status"], "done")
            self.assertEqual(len(result["answer"]), 6000)
        self.collect.assert_not_called()
        self.net.assert_not_called()
        self.assertEqual(stat.S_IMODE(self.audit.stat().st_mode), 0o600)
        rows = self.log()
        self.assertEqual(sum(r["action"] == "assessment" for r in rows), 1)
        self.assertTrue(all(set(r) == {"time", "action", "outcome"} for r in rows))
        for secret in ("PRIVATE", job["id"], page["sample"], self.app.token):
            self.assertNotIn(secret, self.audit.read_text())
        self.center.page = (page["sample"], page["issues"], 0)
        self.api("explain", request, 400)

    def test_no_model_no_cloud_fallback_and_failed_launch_returns_no_details(self):
        self.assets.return_value = None
        emergency = self.emergency()
        self.assertEqual(emergency["status"], "missing")
        self.assertFalse(emergency["snapshot"]["installed"])
        self.assertEqual(emergency["snapshot"]["signals"]["ssh_failed"], 9)
        page = self.api("page", dict(html="<p>Demo</p>"))
        self.assertEqual(self.api("explain", dict(sample=page["sample"]))["status"], "missing")
        self.submit.assert_not_called()
        self.assets.return_value = True
        with patch.object(self.team, "start", side_effect=OSError("PRIVATE")):
            failed = self.emergency()
            self.assertEqual(failed["status"], "error")
            self.assertNotIn("PRIVATE", json.dumps(failed))
        self.switch.assert_not_called()

    def test_ticket_is_one_time_exact_expiring_and_never_grants_another_action(self):
        first = self.ticket("network.off")
        second = self.ticket("network.off")
        self.api("confirm", first, 400)
        self.api("confirm", second, 400)
        for overrides in (
            dict(action="ai.pause"),
            dict(confirmed=1),
            dict(confirmed=False),
            dict(ticket="wrong"),
            dict(ticket="é"),
            dict(ticket={}),
        ):
            valid = self.ticket("network.off")
            self.api("confirm", dict(valid, **overrides), 400)
            self.api("confirm", valid, 400)
        valid = self.ticket("network.off")
        self.center.ticket = (*self.center.ticket[:2], 0)
        self.api("confirm", valid, 400)
        self.assertFalse(self.team.remote_paused)
        self.switch.assert_not_called()
        self.assertFalse(self.audit.exists())

    def test_simultaneous_confirmations_perform_exactly_one_switch(self):
        ticket = self.ticket("network.off")
        barrier = threading.Barrier(3)
        self.switch.return_value = dict(enabled=False, permitted=True)

        def confirm(_):
            barrier.wait(timeout=3)
            return self.request("/api/defense/confirm", ticket)[0]

        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(sorted(pool.map(confirm, range(3))), [200, 400, 400])
        self.switch.assert_called_once_with(False)
        self.assertEqual([row["outcome"] for row in self.log()], ["confirmed", "done"])

    def test_isolation_and_restoration_need_independent_consent_and_current_state(self):
        def switch(enabled):
            self.net.return_value = dict(enabled=enabled, permitted=True)
            return self.net.return_value

        self.switch.side_effect = switch
        stale = self.ticket("network.off")
        self.net.return_value = dict(enabled=False, permitted=True)
        self.api("confirm", stale, 400)
        self.api("prepare", dict(action="network.on"), 400)
        self.switch.assert_not_called()
        self.net.return_value = dict(enabled=True, permitted=False)
        self.api("prepare", dict(action="network.off"), 400)
        self.net.return_value = dict(enabled=True, permitted=True)
        self.assertTrue(self.api()["network"]["enabled"])
        for target in (False, True):
            action = "network.on" if target else "network.off"
            ticket = self.ticket(action)
            changed = self.api("confirm", ticket)
            self.assertIs(changed["network"]["enabled"], target)
            self.api("confirm", ticket, 400)
            snap = self.api()
            self.assertEqual(snap["isolated_here"], not target)
            self.assertIs(snap["network"]["enabled"], target)
            self.assertNotIn(ticket["ticket"], self.audit.read_text())
        self.assertEqual([c.args for c in self.switch.call_args_list], [(False,), (True,)])

    def test_audit_failure_blocks_action_and_failed_action_does_not_grant_restore(self):
        self.audit.parent.mkdir(mode=0o700, exist_ok=True)
        untouched = self.root / "untouched"
        untouched.write_text("keep")
        self.audit.symlink_to(untouched)
        self.api("confirm", self.ticket("network.off"), 400)
        self.assertFalse(self.api()["audit_available"])
        self.assertEqual(untouched.read_text(), "keep")
        self.switch.assert_not_called()
        self.audit.unlink()
        self.switch.side_effect = ValueError("PRIVATE")
        failed = self.api("confirm", self.ticket("network.off"), 400)
        self.assertNotIn("PRIVATE", json.dumps(failed))
        self.assertEqual([r["outcome"] for r in self.log()], ["confirmed", "failed"])
        self.assertFalse(self.api()["isolated_here"])

    def test_pause_resume_preserves_local_job_and_revokes_old_remote_access(self):
        lease = self.team.remote_access()
        key = self.emergency()["id"]
        request = self.ticket("ai.pause")
        self.assertFalse(self.api()["remote_paused"])
        self.assertEqual(self.api("confirm", request), dict(remote_paused=True, cancelling=False))
        self.assertTrue(self.api()["remote_paused"])
        self.assertFalse(self.team.cancel.is_set())
        self.assertEqual(self.complete(key)["status"], "done")
        self.api("prepare", dict(action="ai.pause"), 400)
        with self.assertRaises(PermissionError):
            self.team.remote_access()
        self.assertEqual(self.emergency()["status"], "running")
        counts = json.loads(self.prompt().splitlines()[-1])
        self.assertTrue(counts["networking_enabled"])
        self.assertTrue(counts["remote_ai_paused"])
        self.api("confirm", self.ticket("ai.resume"))
        self.assertFalse(self.api()["remote_paused"])
        self.assertFalse(self.team.remote_access().is_set())
        with self.assertRaises(PermissionError):
            self.team.remote_access(lease)
        self.switch.assert_not_called()

    def test_pause_interrupts_a_machine_client_but_resume_cannot_restart_it(self):
        key = self.team.start("Synthetic client task", "solo", [], client=True)["id"]
        self.assertTrue(self.api()["remote_running"])
        self.assertEqual(self.emergency()["status"], "busy")
        self.assertFalse(self.team.cancel.is_set())
        paused = self.api("confirm", self.ticket("ai.pause"))
        self.assertTrue(paused["cancelling"])
        self.api("confirm", self.ticket("ai.resume"))
        self.assertTrue(self.team.cancel.is_set())
        run, *args = self.submit.call_args.args
        run(*args)
        self.assertEqual(self.team.get(key, client=True)["status"], "cancelled")
        self.laptop.assert_not_called()
        self.switch.assert_not_called()

    def test_existing_report_archive_exposes_only_titles_dates_and_status(self):
        self.assertEqual(self.api("archive"), {"reports": []})
        self.assertFalse((self.root / "bounty-reports").exists())
        store = bounty_cases.Cases(self.root)
        item = store.save(
            dict(
                id="",
                revision="",
                title="Demo report",
                status="draft",
                program="PRIVATE_PROGRAM",
                valid_until="",
                scope="PRIVATE_SCOPE",
                observed="PRIVATE_OBS",
                contact="PRIVATE_CHANNEL",
                evidence="PRIVATE_NOTE",
                impact="PRIVATE_IMPACT",
                mitigation="PRIVATE_FIX",
            )
        )
        self.assertEqual(
            self.api("archive"),
            {"reports": [dict(title="Demo report", updated=item["updated"], status="draft")]},
        )
        self.submit.assert_not_called()
        self.collect.assert_not_called()
        self.net.assert_not_called()
