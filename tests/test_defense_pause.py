"""Session-only AI pause with synthetic local HTTP and simulated workers."""

import json
from unittest.mock import patch

import test_cloud_team
import test_phone
import test_release

from jarvis import agents, phone, phone_agent


class RemotePause(test_cloud_team.TeamFixture):
    def test_browser_solo_survives_pause_and_can_start_again(self):
        for value in (0, 1, "true", None, {}):
            with self.assertRaises(ValueError):
                self.team.pause_remote(value)
        self.assertFalse(self.team.remote_paused)
        job = self.team.start("Local counts", "solo", [])["id"]
        for _ in range(2):
            self.assertEqual(
                self.team.pause_remote(True), dict(remote_paused=True, cancelling=False)
            )
        self.assertFalse(self.team.cancel.is_set())
        self.assertEqual(self.complete(job)["status"], "done")
        job = self.team.start("Local summary", "solo", [])["id"]
        self.assertEqual(self.complete(job)["status"], "done")
        self.describe.assert_not_called()
        self.post.assert_not_called()

    def test_no_remote_activity_or_new_cloud_sessions(self):
        self.team.pause_remote(True)
        for mode in ("delegate", "parallel", "review", "lead", "openai", "subscription"):
            with self.subTest(mode=mode), self.assertRaises(PermissionError):
                self.team.start("Do nothing", mode, ["spruce"])
        with self.assertRaises(PermissionError):
            self.team.openai_settings({"action": "connect", "key": test_cloud_team.fake_key()})
        for client in (True, False):
            status = self.team.status(client)
            self.assertTrue(status["remote_paused"])
            self.assertEqual([d["id"] for d in status["agents"]], ["local"])
        self.assertFalse(status["subscriptions"])
        self.assertEqual(status["openai"]["session"], self.session)
        self.assertFalse(self.team.openai_settings({"action": "forget"})["configured"])
        agents.phone_agent.describe.assert_not_called()
        self.describe.assert_not_called()
        self.submit.assert_not_called()
        self.post.assert_not_called()

    def test_remote_jobs_stay_cancelled_after_resume(self):
        for peer in ("iphone", "spruce", "cloud"):
            job = (
                self.start(agents=[])
                if peer == "cloud"
                else self.team.start("Sample", "delegate", [peer])["id"]
            )
            self.assertTrue(self.team.pause_remote(True)["cancelling"])
            self.assertTrue(self.team.cancel.is_set())
            self.assertFalse(self.team.pause_remote(False)["remote_paused"])
            self.assertEqual(self.complete(job)["status"], "cancelled")
        self.post.assert_not_called()
        self.worker.assert_not_called()
        self.phone.assert_not_called()
        self.assertEqual(self.team.openai.status()["session"], self.session)
        job = self.team.start("New task", "delegate", ["spruce"])["id"]
        self.assertEqual(self.complete(job)["status"], "done")
        self.worker.assert_called_once()

    def test_external_client_solo_stops(self):
        job = self.team.start("Client task", "solo", [], client=True)["id"]
        self.assertTrue(self.team.pause_remote(True)["cancelling"])
        fn, *args = self.submit.call_args.args
        fn(*args)
        self.assertEqual(self.team.get(job, client=True)["status"], "cancelled")
        self.laptop.assert_not_called()

    def test_preflight_cannot_outlive_pause_even_after_resume(self):
        def interrupt(*args):
            self.team.pause_remote(True)
            self.team.pause_remote(False)
            return self.peers

        self.describe.side_effect = interrupt
        with self.assertRaises(PermissionError):
            self.team.start("Race", "delegate", ["spruce"])
        self.app.learning.yield_to_chat.assert_not_called()
        with patch.object(agents.subscription_lead.Receipt, "issue") as issue:
            with self.assertRaises(PermissionError):
                self.team.subscription(
                    dict(
                        action="prepare",
                        provider="codex",
                        prompt="Race",
                        agents=["spruce"],
                        cloud_peers={"spruce": "private-revision"},
                    )
                )
            issue.assert_not_called()
        self.submit.assert_not_called()
        self.assertIsNone(self.team.running)

    def test_cloud_plan_and_pending_tool_approvals_do_not_revive(self):
        self.worker.return_value = dict(
            answer='{"request":{"name":"list_files","arguments":{"path":"."}}}'
        )
        with patch.object(self.team.requests, "_allowed", return_value=True):
            task = self.team.start("List", "delegate", ["spruce"], True)
            (proposal,) = self.complete(task["id"])["requests"]
        self.assertEqual(proposal["status"], "pending")
        self.team._receipt = object()
        self.team.pause_remote(True)
        self.assertIsNone(self.team._receipt)
        self.assertEqual(self.team.get(task["id"])["requests"], [])
        with self.assertRaises(PermissionError):
            self.team.decision(task["id"], proposal["id"], True)
        self.team.pause_remote(False)
        with self.assertRaises(ValueError):
            self.team.decision(task["id"], proposal["id"], True)

    def test_browser_and_machine_routes(self):
        self.serve()
        self.team.pause_remote(True)
        cli = {"Authorization": "Bearer " + self.app.agent_token}
        solo = dict(prompt="Do nothing", mode="solo", agents=[])
        remote = dict(prompt="Do nothing", mode="delegate", agents=["spruce"])
        with patch.object(agents.subscription_lead, "check") as check:
            for path, body in [
                ("run", remote),
                ("run", self.params),
                ("subscription", {"action": "check"}),
                ("configure", dict(agent="iphone", enabled=True)),
                ("inventory", dict(agent="spruce", action="check", revision="stale")),
                ("inventory", dict(agent="spruce", action="enable", revision="stale")),
            ]:
                with self.subTest(path=path):
                    self.assertEqual(self.request("/api/agents/" + path, body)[0], 403)
            check.assert_not_called()
        self.assertEqual(self.request("/api/agents/run", solo, cli)[0], 403)
        self.assertEqual(self.request("/api/agents/run", remote, cli)[0], 403)
        self.describe.assert_not_called()
        self.submit.assert_not_called()
        code, raw, _ = self.request("/api/agents/run", solo)
        self.assertEqual(code, 202)
        self.assertEqual(self.complete(json.loads(raw)["id"])["status"], "done")


class PhonePause(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.app = test_release.WebApp(self.agent, "synthetic-browser-" * 3)
        self.team = self.app.team
        self.addCleanup(self.app.executor.shutdown)
        self.addCleanup(self.team.stop)
        self.addCleanup(phone_agent.forget, self.app)
        self.call = self.enterContext(patch.object(phone, "_call"))
        self.settings = dict(test_phone.CONFIG, model="test-phone")

    def test_existing_pairing_survives_pause_and_can_be_forgotten(self):
        def models(body, *, guard):
            guard.pin(8, "fictional")
            return test_phone.MODELS

        self.call.side_effect = models
        info = phone_agent.authorize(self.app, self.settings)
        self.team.pause_remote(True)
        self.call.reset_mock()
        with self.assertRaises(PermissionError):
            phone_agent.authorize(self.app, self.settings)
        self.assertFalse(phone_agent.describe(self.app)["online"])
        self.call.assert_not_called()
        self.team.pause_remote(False)
        self.assertEqual(phone_agent.describe(self.app)["expires_at"], info["expires_at"])
        self.assertTrue(phone_agent.describe(self.app)["enabled"])
        self.team.pause_remote(True)
        self.assertIsNone(phone_agent.forget(self.app)["expires_at"])

    def test_standalone_phone_and_identity_requests_blocked(self):
        self.team.pause_remote(True)
        for body, chat in [(test_phone.CHAT, True), (test_phone.CONFIG, False)]:
            with self.assertRaises(PermissionError):
                phone.run(body, chat, self.app)
        with patch.object(phone.phone_tls, "preview") as preview:
            with self.assertRaises(PermissionError):
                phone.identity(dict(address="", port=11434, transport="usb"), self.app)
            preview.assert_not_called()
        self.call.assert_not_called()

    def test_scratchpad_pause_between_model_check_and_sending_text(self):
        def models(body):
            self.team.pause_remote(True)
            self.team.pause_remote(False)
            return test_phone.MODELS

        self.call.side_effect = models
        with self.assertRaises(PermissionError):
            phone.run(test_phone.CHAT, True, self.app)
        self.call.assert_called_once()
        self.assertFalse(self.app.phone_lock.locked())
