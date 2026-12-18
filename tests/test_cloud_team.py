"""Browser-authorized OpenAI orchestration with loopback HTTP and in-memory model doubles."""

import json
import threading
from contextlib import contextmanager
from unittest.mock import Mock, patch

import test_release

from jarvis import agent_inspection, agents, openai_lead
from jarvis.streaming import Cancelled


def fake_key(label="test"):
    return "sk-" + label * 10


class TeamFixture(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        super().setUp()
        self.app = test_release.WebApp(self.agent, "synthetic-browser-" * 3)
        self.team = self.app.team
        self.addCleanup(self.team.stop)
        self.addCleanup(self.app.executor.shutdown)
        self.submit = self.enterContext(patch.object(self.app.executor, "submit"))
        self.enterContext(patch.object(agents.coder, "assets", return_value=None))
        self.enterContext(patch.object(agents.coder, "download_status", return_value=None))
        self.assets = self.enterContext(patch.object(agents.qwen4, "assets", return_value=True))
        self.enterContext(patch.object(self.app.learning, "yield_to_chat"))
        self.enterContext(patch.object(agents, "coordinator", self.local_runner))
        self.laptop = Mock(return_value=dict(answer="Draft from laptop"))
        self.worker = self.enterContext(
            patch.object(self.team.registry, "ask", return_value=dict(answer="Peer reply"))
        )
        self.phone = self.enterContext(
            patch.object(agents.phone_agent, "ask", return_value=dict(answer="Phone reply"))
        )
        self.peers = [
            dict(
                id=k,
                label="Private PC name",
                kind="ssh",
                capabilities=["coding", "review"],
                revision="private-revision",
                online=True,
                busy=False,
                enabled=True,
            )
            for k in ("spruce", "birch", "oak", "fir")
        ]
        self.describe = self.enterContext(
            patch.object(self.team.registry, "describe", return_value=self.peers)
        )
        self.enterContext(
            patch.object(
                agents.phone_agent,
                "describe",
                return_value=dict(
                    id="iphone",
                    kind="phone",
                    capabilities=["review"],
                    online=True,
                    busy=False,
                    enabled=True,
                    expires_at="private-expiry",
                ),
            )
        )
        self.post = self.enterContext(patch.object(openai_lead, "_post", side_effect=self.model))
        self.calls = []
        self.roles = "RC"
        self.final = "Verified final"
        self.session = self.team.openai_settings({"action": "connect", "key": fake_key()})[
            "session"
        ]
        self.params = dict(
            prompt="Compare two implementations.",
            mode="openai",
            agents=["spruce"],
            allow_tools=False,
            cloud_consent=True,
            cloud_model=openai_lead.MODELS[0],
            cloud_session=self.session,
            cloud_peers={"spruce": "private-revision"},
        )

    @contextmanager
    def local_runner(self, *args):
        yield self.laptop

    def model(self, payload, timeout, authorize, sockets):
        data = json.loads(payload)
        self.calls.append(data)
        return dict(
            answer=self.roles if len(self.calls) == 1 else self.final,
            input_tokens=12,
            generated_tokens=5,
        )

    def start(self, **updates):
        if "agents" in updates:
            updates.setdefault(
                "cloud_peers",
                {
                    k: "private-expiry" if k == "iphone" else "private-revision"
                    for k in updates["agents"]
                },
            )
        return self.team.start(**{**self.params, **updates})["id"]

    def complete(self, key):
        fn, *args = self.submit.call_args.args
        fn(*args)
        return self.team.get(key)

    def serve(self):
        with (
            patch.object(self.app.watcher, "start"),
            patch.object(self.app.learning, "start"),
            patch.object(self.app.background, "start"),
        ):
            self.server = test_release.LocalServer(("127.0.0.1", 0), self.app)
        thread = threading.Thread(
            target=self.server.serve_forever, kwargs=dict(poll_interval=0.01), daemon=True
        )
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)


class CloudTeam(TeamFixture):
    def test_no_authorization_no_dispatch(self):
        for updates in (
            {"cloud_session": None},
            {"cloud_session": "wrong"},
            {"client": True},
            {"allow_tools": True},
            {"cloud_consent": False},
            {"cloud_consent": 1},
            {"cloud_model": "other"},
            {"cloud_peers": None},
            {"cloud_peers": {}},
            {"cloud_peers": {"spruce": "earlier-revision"}},
            {"agents": ["iphone"], "cloud_peers": {"iphone": "earlier-expiry"}},
            {"cloud_peers": {"spruce": "private-revision", "birch": "extra"}},
            {"mode": "lead"},
            {"agents": ["planner"]},
            {"agents": ["local"]},
            {"agents": ["missing"]},
            {"agents": ["spruce"] * 2},
            {"prompt": "Paste " + fake_key()},
            {"prompt": self.app.token},
            {"prompt": "x" * 11990, "agents": ["iphone"]},
        ):
            with self.subTest(case=list(updates)):
                with self.assertRaises((PermissionError, ValueError)):
                    self.start(**updates)
        self.assets.return_value = None
        with self.assertRaisesRegex(ValueError, "local Qwen"):
            self.start()
        self.post.assert_not_called()
        self.worker.assert_not_called()
        self.submit.assert_not_called()

    def test_only_the_task_roles_and_bounded_drafts_leave_the_computer(self):
        self.roles = "RCV"
        self.worker.return_value = dict(answer="a" * 4500 + "truncated marker")
        job = self.complete(self.start(agents=["spruce", "iphone"], deadline_s=60))
        self.assertEqual(
            (job["mode"], job["status"], job["answer"]), ("openai", "done", self.final)
        )
        self.assertEqual(job["cloud_model"], self.params["cloud_model"])
        self.assertEqual(job["assignment_source"], "openai")
        self.assertEqual(
            job["assignments"],
            {"local": "Reasoning", "spruce": "Implementation", "iphone": "Verification"},
        )
        self.assertEqual(len(self.calls), 2)
        plan, review = self.calls
        self.assertIn(self.params["prompt"], plan["input"])
        self.assertNotIn("Peer reply", plan["input"])
        self.assertIn("Draft from laptop", review["input"])
        self.assertIn("Phone reply", review["input"])
        self.assertIn("a" * 4500, review["input"])
        self.assertNotIn("truncated marker", review["input"])
        self.assertTrue(all(not c["store"] and "tools" not in c for c in self.calls))
        self.assertEqual(self.worker.call_args.kwargs["expected_revision"], "private-revision")
        self.assertEqual(self.phone.call_args.kwargs["expected_expiry"], "private-expiry")
        self.assertTrue(64 <= self.worker.call_args.kwargs["limit"] <= 36 * 14)
        self.assertTrue(self.worker.call_args.kwargs["allow_partial"])
        self.assertEqual(job["requests"], [])
        self.assertTrue(job["results"][0]["planning"])
        self.assertEqual(job["results"][-1]["generated_tokens"], 5)
        self.assertNotIn(self.session, json.dumps(job))
        for secret in (
            "spruce",
            "iphone",
            "private-expiry",
            "private-revision",
            "Private PC name",
            str(self.root),
            self.app.token,
            self.session,
            fake_key(),
        ):
            self.assertNotIn(secret, json.dumps(self.calls))
        for call in (self.laptop, self.worker, self.phone):
            self.assertNotIn(fake_key(), str(call.call_args))
            self.assertNotIn(self.session, str(call.call_args))

    def test_laptop_alone_does_not_probe_remote_peers(self):
        self.roles = "V"
        job = self.complete(self.start(agents=[]))
        self.assertEqual([r["agent"] for r in job["results"]], ["planner", "local", "synthesis"])
        self.describe.assert_not_called()
        self.worker.assert_not_called()
        self.phone.assert_not_called()
        self.assertEqual(job["status"], "done")

    def test_full_team_and_diagnostics(self):
        self.roles = "RCCCV"
        key = self.start(agents=["spruce", "oak", "fir", "iphone"])
        self.assertEqual(len(self.team.get(key)["participants"]), 7)
        job = self.complete(key)
        self.assertEqual(len(job["results"]), 7)
        report = agent_inspection.snapshot(self.app)["report"]
        self.assertIn("OpenAI planning", report)
        self.assertIn("final OpenAI review", report)
        self.assertNotIn(
            "unavailable.", report.split("Stage durations")[0].split("Latest task")[-1]
        )
        self.assertNotIn("spruce", report)

    def test_untrusted_planner_cannot_add_recipients_or_actions(self):
        self.roles = '{"request":{"name":"list_files","arguments":{"path":"."}}}'
        job = self.complete(self.start())
        self.assertEqual(job["assignment_source"], "capabilities")
        self.assertEqual(self.worker.call_count, 1)
        self.assertEqual(self.worker.call_args.args[0], "spruce")
        for data in [
            str(self.worker.call_args),
            str(self.laptop.call_args),
            json.dumps(job),
            str(self.calls),
        ]:
            self.assertNotIn("list_files", data)
        self.assertFalse(job["requests"])

    def test_secret_and_action_proposals_are_never_forwarded(self):
        self.worker.return_value = dict(answer=fake_key("peer"))
        self.phone.return_value = dict(
            answer='{"request":{"name":"list_files","arguments":{"path":"."}}}'
        )
        job = self.complete(self.start(agents=["spruce", "iphone"]))
        self.assertIn("some workers unavailable", job["stage"])
        self.assertNotIn(fake_key("peer"), str(self.calls) + str(job))
        self.assertNotIn("list_files", str(self.calls) + str(job))
        self.assertEqual(job["requests"], [])
        self.assertEqual(len(self.calls), 2)

    def test_no_drafts_no_second_charge(self):
        self.worker.side_effect = ValueError("private-worker-error")
        self.laptop.return_value = dict(answer="Authorization: Bearer " + self.app.agent_token)
        job = self.complete(self.start())
        self.assertEqual(job["status"], "error")
        self.assertNotIn("private-worker-error", str(job))
        self.assertEqual(len(self.calls), 1)

    def test_cloud_proposal_is_rejected(self):
        self.final = '{"request":{"name":"list_files","arguments":{"path":"."}}}'
        job = self.complete(self.start())
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["requests"], [])
        self.assertNotIn("list_files", str(job))

    def test_failure_preserves_local_reply_without_retry_or_silent_fallback(self):
        self.post.side_effect = [dict(answer="RC"), OSError("private transport error")]
        job = self.complete(self.start())
        self.assertEqual(job["status"], "error")
        self.assertIn("Draft from laptop", str(job))
        self.assertNotIn("private transport error", str(job))
        self.assertEqual(job["answer"], "")
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(self.worker.call_count, 1)

    def test_forget_and_cancel_prevent_calls(self):
        for action in ("cancel", "forget"):
            key = self.start()
            if action == "forget":
                self.team.openai_settings(dict(action="forget"))
            else:
                self.team.interrupt(key)
            self.assertEqual(self.complete(key)["status"], "cancelled")
        self.worker.assert_not_called()
        self.post.assert_not_called()

    def test_disconnect_during_drafting_stops_final_call(self):
        def stop(*a, **kw):
            self.team.openai_settings(dict(action="forget"))
            raise Cancelled("Cancelled")

        self.laptop.side_effect = stop
        job = self.complete(self.start(agents=[]))
        self.assertEqual(job["status"], "cancelled")
        self.assertEqual(len(self.calls), 1)

    def test_rotation_and_expiry(self):
        self.team.openai_settings({"action": "connect", "key": fake_key("next")})
        with self.assertRaises(ValueError):
            self.start()
        key = self.start(cloud_session=self.team.openai.status()["session"])
        with self.assertRaises(ValueError):
            self.team.openai_settings(dict(action="connect", key=fake_key()))
        self.team.openai.forget()
        self.assertEqual(self.complete(key)["status"], "error")
        self.post.assert_not_called()

    def test_local_modes_cannot_trigger_openai(self):
        key = self.team.start("Explain this local example: password=example", "solo", [])["id"]
        self.assertEqual(self.complete(key)["status"], "done")
        self.post.assert_not_called()
        with self.assertRaises(ValueError):
            self.team.start("accidental paste " + fake_key(), "delegate", ["spruce"])

    def test_browser_scopes_and_strict_body(self):
        self.serve()
        headers = {"Authorization": "Bearer " + self.app.agent_token}
        route = "/api/agents/openai"
        connection = dict(action="connect", key=fake_key())
        self.assertEqual(self.request(route, connection, headers)[0], 403)
        self.assertEqual(
            self.request(route, connection, {"Origin": "https://invalid.example"})[0], 403
        )
        self.assertEqual(self.request("/api/agents/run", self.params, headers)[0], 403)
        self.assertEqual(self.request(route, dict(connection, extra="unexpected"))[0], 400)
        self.assertEqual(self.request(route + "?key=forbidden", connection)[0], 400)
        self.assertEqual(self.request(route, dict(connection, key="x" * 1500))[0], 400)
        code, raw, _ = self.request(route, connection)
        self.assertEqual(code, 200)
        self.assertNotIn(fake_key().encode(), raw)
        session = json.loads(raw)["session"]
        _, body, _ = self.request("/api/agents", headers=headers)
        self.assertNotIn("openai", json.loads(body))
        self.assertNotIn(session.encode(), body)
        _, body, _ = self.request("/api/agents")
        self.assertEqual(json.loads(body)["openai"]["session"], session)
        self.assertNotIn(fake_key().encode(), body)
        self.assertEqual(
            self.request("/api/agents/run", dict(self.params, cloud_session=session))[0], 202
        )
        self.assertEqual(self.request(route, {"action": "forget"})[0], 200)
        self.post.assert_not_called()
