"""Use an ephemeral loopback server, generated credentials and synthetic workers only."""

import contextlib
import importlib.util
import io
import json
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import test_release

from jarvis import agents
from jarvis.streaming import Cancelled

_spec = importlib.util.spec_from_file_location(
    "jarvis_agents", Path(__file__).parents[1] / "scripts/jarvis_agents.py"
)
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)
JOB = "a" * 32


def invoke(test, *argv, text="", code=0):
    out, err = io.StringIO(), io.StringIO()
    with (
        patch.object(sys, "stdin", io.StringIO(text)),
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        actual = cli.main(argv)
    test.assertFalse(err.getvalue())
    test.assertEqual(actual, code)
    test.assertEqual(len(out.getvalue().splitlines()), 1)
    return json.loads(out.getvalue())


class ClientTests(unittest.TestCase):
    def test_ask_submits_once_waits_and_exposes_only_final_text(self):
        task = "Check the boundary case.\n"
        base = dict(id=JOB, results=[dict(agent="helper", answer="private draft")])
        replies = [
            {"id": JOB},
            dict(base, status="running", can_skip_results=True),
            dict(base, status="done", answer="Line 1\nLine 2 🚀", stage="private details"),
        ]
        with (
            patch.object(cli, "request", side_effect=replies) as send,
            patch.object(cli.time, "sleep"),
        ):
            got = invoke(
                self,
                "ask",
                "--mode",
                "lead",
                "--agent",
                "helper",
                "--lead-style",
                "fast",
                "--deadline",
                "120",
                text=task,
            )
        self.assertEqual(got, dict(id=JOB, status="done", answer="Line 1\nLine 2 🚀"))
        submit, poll, again = send.call_args_list
        self.assertEqual(
            submit.args,
            (
                "/run",
                dict(
                    prompt=task,
                    mode="lead",
                    agents=["helper"],
                    lead_style="fast",
                    allow_tools=False,
                    deadline_s=120,
                ),
            ),
        )
        self.assertEqual(poll.args, ("/job?id=" + JOB + "&wait=1",))
        self.assertEqual(again.args, (poll.args[0] + "&known=1",))

    def test_ask_no_workers_by_default_and_no_extra_modes_or_access(self):
        with patch.object(
            cli, "request", side_effect=[{"id": JOB}, dict(id=JOB, status="done", answer="Yes")]
        ) as send:
            self.assertEqual(
                invoke(self, "ask", text="Check"), dict(id=JOB, status="done", answer="Yes")
            )
            self.assertEqual(
                send.call_args_list[0].args[1],
                dict(prompt="Check", mode="solo", agents=[], allow_tools=False),
            )
            send.reset_mock()
            for args in (
                ["--mode", "parallel", "--agent", "helper"],
                ["--mode", "review", "--agent", "helper"],
                ["--mode", "openai"],
                ["--mode", "delegate"],
                ["--agent", "helper"],
                ["--allow-tools"],
                ["--deadline", "14401"],
                ["--lead-style", "fast"],
            ):
                invoke(self, "ask", *args, text="Check", code=2)
            for text in (" ", "x" * 12001):
                invoke(self, "ask", text=text, code=2)
            send.assert_not_called()

    def test_ask_withholds_failed_or_incomplete_replies(self):
        base = dict(id=JOB, status="done", answer="private")
        for job, code in (
            (dict(base, status="error", error="private"), 3),
            (dict(base, status="cancelled"), 3),
            (dict(base, answer=" "), 3),
            (dict(base, answer=["private"]), 3),
            (dict(base, partial=True), 3),
            (dict(base, results=[dict(agent="local", partial=True)]), 3),
            (dict(base, results_unchanged=True), 3),
            (dict(base, requests=[{"content": "private"}]), 1),
            (dict(base, id="b" * 32), 1),
            (cli.ClientError("private"), 1),
            (KeyboardInterrupt(), 130),
        ):
            with patch.object(cli, "request", side_effect=[{"id": JOB}, job]) as send:
                result = invoke(self, "ask", text="private", code=code)
                self.assertEqual(set(result), {"id", "error"})
                self.assertEqual(result["id"], JOB)
                self.assertNotIn("private", result["error"])
                self.assertEqual(send.call_count, 2)

    def test_ask_delegate_fallback_only_for_selected_complete_worker(self):
        row = dict(agent="helper", answer="Done.")
        args = ["ask", "--mode", "delegate", "--agent", "helper"]
        for rows, code in (
            ([row], 0),
            ([dict(row, agent="another")], 3),
            ([dict(row, partial=True)], 3),
            ([dict(row, error="private")], 3),
            ([row, row], 3),
            ([], 3),
        ):
            job = dict(id=JOB, status="done", results=rows)
            with patch.object(cli, "request", side_effect=[{"id": JOB}, job]):
                result = invoke(self, *args, text="Check", code=code)
                if code:
                    self.assertEqual(set(result), {"id", "error"})
                else:
                    self.assertEqual(result, dict(id=JOB, status="done", answer="Done."))

    def test_ask_waits_for_task_deadline_plus_cleanup_without_cancelling(self):
        with (
            patch.object(cli, "request", return_value={"id": JOB}) as send,
            patch.object(cli.time, "monotonic", side_effect=[1, cli.MAX_WAIT_SECONDS + 1]),
        ):
            result = invoke(self, "ask", "--deadline", "14400", text="Check", code=4)
            self.assertEqual(result["id"], JOB)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0], "/run")

    def test_long_jobs_and_wait_grace_match_server_limits(self):
        self.assertEqual(cli.MAX_TASK_SECONDS, agents.MAX_TASK_SECONDS)
        with patch.object(cli, "request", return_value={"id": JOB}) as request:
            for seconds in (1801, 3600, 7200, 14400):
                invoke(self, "run", "--deadline", str(seconds), text="Synthetic")
                self.assertEqual(request.call_args.args[1]["deadline_s"], seconds)
            request.return_value = {"id": JOB, "status": "done"}
            invoke(self, "wait", JOB, "--timeout", "14520")
            self.assertLessEqual(request.call_args.kwargs["timeout"], 15)
            request.reset_mock()
            invoke(self, "run", "--deadline", "14401", text="Synthetic", code=2)
            invoke(self, "wait", JOB, "--timeout", "14521", code=2)
            request.assert_not_called()

    def test_lead_style_is_explicit_and_scoped(self):
        with patch.object(cli, "request", return_value={"id": JOB}) as request:
            for style in ("auto", "fast", "thorough"):
                invoke(
                    self,
                    "run",
                    "--mode",
                    "lead",
                    "--agent",
                    "helper",
                    "--lead-style",
                    style,
                    text="Synthetic",
                )
                self.assertEqual(
                    request.call_args.args[1],
                    dict(
                        mode="lead",
                        agents=["helper"],
                        prompt="Synthetic",
                        lead_style=style,
                        allow_tools=False,
                    ),
                )
            request.reset_mock()
            invoke(self, "run", "--lead-style", "fast", text="Synthetic", code=2)
            invoke(
                self,
                "run",
                "--mode",
                "lead",
                "--agent",
                "helper",
                "--lead-style",
                "unknown",
                text="Synthetic",
                code=2,
            )
            request.assert_not_called()

    def test_reject_invalid_cli_without_network_or_secret_echo(self):
        secret = "sensitive-example"
        cases = [
            ["run", secret],
            ["run", "--agent", "worker1"],
            ["run", "--mode", "delegate"],
            ["run", "--mode", "delegate", "--agent", "local"],
            ["run", "--mode", "parallel", "--agent", "one", "--agent", "one"],
            ["run", "--mode", "review", "--agent", "http://example.invalid/"],
            ["run", "--mode", "review", "--agent", "one", "--allow-tools"],
            ["wait", JOB, "--timeout", "-2"],
            ["cancel", JOB + "?id=other"],
            ["decision"],
            ["configure"],
            ["status", "--token", secret],
        ]
        with patch.object(cli, "token") as token:
            for args in cases:
                with self.subTest(verb=args[0]):
                    result = invoke(self, *args, text="Test", code=2)
                    self.assertNotIn(secret, result["error"])
            for text in (" ", "é" * 12001):
                invoke(self, "run", text=text, code=2)
            token.assert_not_called()

    def test_default_local_and_explicit_collaboration_payload(self):
        for mode, workers in (
            ("solo", []),
            ("parallel", ["helper", "iphone"]),
            ("lead", ["helper"]),
            ("review", ["helper"]),
        ):
            args = ["run"]
            if workers:
                args.extend(["--mode", mode])
                for agent in workers:
                    args.extend(["--agent", agent])
            with patch.object(cli, "request", return_value={"id": JOB}) as send:
                invoke(self, *args, text="🚀 Check 2+2\n")
                send.assert_called_once_with(
                    "/run",
                    {
                        "prompt": "🚀 Check 2+2\n",
                        "agents": workers,
                        "allow_tools": False,
                        "mode": mode,
                    },
                )

    def test_wait_only_polls_and_does_not_cancel_on_timeout(self):
        running = {"id": JOB, "status": "running"}
        with (
            patch.object(cli, "request", return_value=running) as call,
            patch.object(cli.time, "monotonic", side_effect=[1.0, 1.0, 1.9, 2.1]),
            patch.object(cli.time, "sleep"),
        ):
            result = invoke(self, "wait", JOB, "--timeout", "1", code=4)
            self.assertEqual(result["id"], JOB)
            call.assert_called_once_with("/job?id=" + JOB, timeout=1)
        with (
            patch.object(
                cli, "request", side_effect=[running, dict(running, status="done")]
            ) as call,
            patch.object(cli.time, "sleep"),
        ):
            self.assertEqual(invoke(self, "wait", JOB)["status"], "done")
            self.assertEqual(call.call_count, 2)

    def test_wait_reuses_completed_row_count_and_limits_rapid_polls(self):
        row = {"agent": "helper", "answer": "Example"}
        base = dict(id=JOB, status="running", can_skip_results=True)
        replies = [
            dict(base, results=[row]),
            dict(base, results_unchanged=True),
            dict(base, status="done", results=[row]),
        ]
        with (
            patch.object(cli, "request", side_effect=replies) as call,
            patch.object(cli.time, "sleep") as pause,
        ):
            self.assertEqual(invoke(self, "wait", JOB)["results"], [row])
        self.assertNotIn("known", call.call_args_list[0].args[0])
        for poll in call.call_args_list[1:]:
            self.assertTrue(poll.args[0].endswith("&wait=1&known=1"))
        self.assertTrue(all(item.args[0] > 0.5 for item in pause.call_args_list))

    def test_mismatched_job_and_pending_tool_data_are_not_returned(self):
        for reply in [
            {"id": "b" * 32, "status": "done"},
            {"id": JOB, "status": "done", "requests": [{"result": "private tool output"}]},
            {"id": JOB, "status": "malformed"},
        ]:
            with patch.object(cli, "request", return_value=reply):
                self.assertNotIn("private tool output", invoke(self, "job", JOB, code=1)["error"])

    def test_no_redirects_proxies_or_credential_echo(self):
        fake = "k" * 43
        with (
            patch.object(cli, "token", return_value=fake),
            patch.object(cli.http.client, "HTTPConnection") as connect,
            patch.dict(os.environ, {"HTTP_PROXY": "http://untrusted.invalid"}),
        ):
            reply = connect.return_value.getresponse.return_value.__enter__.return_value
            reply.headers.get_content_type.return_value = "application/json"
            for status, data in [
                (302, b""),
                (200, json.dumps(dict(agents=[dict(model=fake)])).encode()),
                (200, b"bad-data"),
                (200, b"x" * (cli.MAX_RESPONSE + 1)),
            ]:
                reply.status = status
                reply.read.return_value = data
                self.assertNotIn(fake, invoke(self, "status", code=1)["error"])
            self.assertEqual(connect.call_count, 4)
            for call in connect.call_args_list:
                self.assertEqual(call.args, ("127.0.0.1", 8765))
            self.assertNotIn(fake, invoke(self, "run", text=fake, code=1)["error"])
            self.assertEqual(connect.call_count, 4)


class LocalApiTests(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        super().setUp()
        self.app = test_release.WebApp(self.agent, "synthetic-browser-" * 3)
        with (
            patch.object(self.app.watcher, "start"),
            patch.object(self.app.learning, "start"),
            patch.object(self.app.background, "start"),
        ):
            self.server = test_release.LocalServer(("127.0.0.1", 0), self.app)
        self.path = self.root / "agent-client-token"
        self.enterContext(patch.object(cli, "TOKEN_FILE", self.path))
        self.enterContext(patch.object(cli, "PORT", self.server.server_port))
        self.enterContext(patch.object(agents.coder, "assets", return_value=None))
        self.enterContext(patch.object(agents.coder, "download_status", return_value=None))
        self.enterContext(patch.object(agents.qwen4, "assets", return_value=None))
        self.enterContext(
            patch.object(agents, "coordinator", side_effect=AssertionError("unexpected inference"))
        )
        self.enterContext(
            patch.object(
                self.app.team.registry,
                "describe",
                return_value=[
                    dict(
                        id="helper",
                        label="Synthetic worker",
                        kind="ssh",
                        model="fake",
                        enabled=True,
                        online=True,
                        busy=False,
                    )
                ],
            )
        )
        self.worker = self.enterContext(patch.object(self.app.team.registry, "ask"))
        self.worker.return_value = dict(answer="Check the empty input.", tokens_per_second=2.5)
        thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def tearDown(self):
        self.doCleanups()
        super().tearDown()

    def submit(self):
        return invoke(
            self, "run", "--mode", "delegate", "--agent", "helper", text="Test this snippet."
        )["id"]

    def test_ask_laptop_lead_and_worker_over_scoped_http(self):
        with patch.object(agents, "coordinator") as coordinator:
            local = coordinator.return_value.__enter__.return_value
            local.return_value = {"answer": "Laptop reply"}
            for options, answer in (
                ([], "Laptop reply"),
                (["--mode", "delegate", "--agent", "helper"], self.worker.return_value["answer"]),
                (["--mode", "lead", "--lead-style", "fast", "--agent", "helper"], "Laptop reply"),
            ):
                result = invoke(self, "ask", *options, text="Check the small snippet.")
                job_id = result["id"]
                self.assertRegex(job_id, cli.JOB_ID)
                self.assertEqual(result, dict(id=job_id, status="done", answer=answer))
                self.assertEqual(self.app.team.get(job_id, client=True)["requests"], [])
            self.assertEqual(self.worker.call_count, 2)
            self.assertIsNone(self.app.team.jobs.get(False))

    def test_ask_scoped_token_never_sent_in_prompt_or_returned_in_answer(self):
        options = ["ask", "--mode", "delegate", "--agent", "helper"]
        secret = self.app.agent_token
        output = invoke(self, *options, text=secret, code=1)
        self.assertNotIn(secret, json.dumps(output))
        self.worker.assert_not_called()
        self.worker.return_value = {"answer": secret}
        output = invoke(self, *options, text="Check", code=1)
        self.assertEqual(set(output), {"id", "error"})
        self.assertNotIn(secret, json.dumps(output))
        self.worker.assert_called_once()

    def test_inspection_is_read_only_and_scoped(self):
        self.assertIn("No task history", invoke(self, "inspect")["report"])
        job = self.submit()
        invoke(self, "wait", job)
        self.worker.reset_mock()
        data = invoke(self, "inspect")
        self.assertEqual(set(data), {"report"})
        self.assertIn("Latest task done", data["report"])
        self.assertNotIn("Check the empty input", data["report"])
        self.assertNotIn(job, data["report"])
        code, raw, _ = self.request("/api/agents/inspection")
        browser = json.loads(raw)
        self.assertEqual(code, 200)
        self.assertIn("No task history", browser["report"])
        self.assertNotIn("Latest task done", browser["report"])
        self.assertEqual(self.request("/api/agents/inspection?version=0")[0], 400)
        self.assertEqual(self.request("/api/agents/inspection", {})[0], 400)
        self.worker.assert_not_called()

    def test_submit_lookup_wait_scope_and_superseded_job(self):
        self.assertIsNone(invoke(self, "status")["job"])
        key = self.submit()
        result = invoke(self, "wait", key, "--timeout", "5")
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["answer"], "Check the empty input.")
        self.assertEqual(result["requests"], [])
        self.assertEqual(result["results"][0]["tokens_per_second"], 2.5)
        self.assertEqual(invoke(self, "job", key)["id"], key)
        self.assertEqual(invoke(self, "status")["job"]["id"], key)
        self.assertEqual(self.worker.call_count, 1)
        self.assertEqual(self.worker.call_args.args[:2], ("helper", "Test this snippet."))
        self.assertEqual(self.request("/api/agents/job?id=" + key)[0], 400)
        self.assertEqual(self.request("/api/agents/cancel", dict(id=key))[0], 400)
        second = self.submit()
        self.assertNotEqual(key, second)
        self.assertEqual(invoke(self, "wait", second)["status"], "done")
        invoke(self, "cancel", key, code=1)
        invoke(self, "job", key, code=1)

    def test_bounded_wait_url_uses_same_session_and_strict_query(self):
        key = self.submit()
        headers = {"Authorization": "Bearer " + self.app.agent_token}
        path = "/api/agents/job?id=" + key
        self.assertEqual(self.request(path + "&wait=1")[0], 400)
        self.assertEqual(self.request(path + "&wait=1", headers=headers)[0], 200)
        self.assertEqual(self.request(path + "&wait=1&known=1", headers=headers)[0], 200)
        self.assertEqual(self.request(path + "&wait=1&known=1")[0], 400)
        for extra in (
            "&wait=0",
            "&wait=1&wait=1",
            "&wait=",
            "&wat=1",
            "&id=other",
            "&known=1",
            "&wait=1&known=",
            "&wait=1&known=8",
            "&wait=1&known=01",
            "&wait=1&known=1&known=2",
            "&wait=1&known=-1",
        ):
            self.assertEqual(self.request(path + extra, headers=headers)[0], 400)

    def test_cancel_running_job(self):
        started = threading.Event()

        def answer(name, prompt, cancel, *, limit):
            started.set()
            if cancel.wait(4):
                raise Cancelled("stopped")
            raise AssertionError("Missing cancellation")

        self.worker.side_effect = answer
        key = self.submit()
        self.assertTrue(started.wait(2))
        self.assertEqual(invoke(self, "job", key)["status"], "running")
        self.assertTrue(invoke(self, "cancel", key)["ok"])
        self.assertEqual(invoke(self, "wait", key, code=3)["status"], "cancelled")

    def test_browser_ownership_tools_and_admin_are_enforced_by_server(self):
        job = self.app.team.start("Browser task", "delegate", ["helper"])["id"]
        headers = {"Authorization": "Bearer " + self.app.agent_token}
        for path, body, expected in [
            ("/api/agents/decision", dict(id=job, request_id="none", approve=True), 403),
            ("/api/agents/configure", dict(agent="helper", enabled=False), 403),
            (
                "/api/agents/run",
                dict(agents=["helper"], prompt="test", mode="delegate", allow_tools=True),
                400,
            ),
            ("/api/agents/job?id=" + job, None, 400),
            ("/api/agents/cancel", dict(id=job), 400),
            ("/api/runtime", None, 403),
        ]:
            self.assertEqual(self.request(path, body, headers)[0], expected)
        self.assertIsNone(invoke(self, "status")["job"])

    def test_rotated_and_revoked_credentials(self):
        invoke(self, "status")
        new_key = "z" * 43
        self.app.agent_token = new_key
        invoke(self, "status", code=1)
        self.path.write_text(new_key + "\n")
        invoke(self, "status")
        self.path.unlink()
        invoke(self, "status", code=1)

    def test_reject_unsafe_token_files(self):
        alternate = self.root / "copy"
        with patch.object(cli.http.client, "HTTPConnection") as connect:
            self.path.chmod(0o644)
            invoke(self, "status", code=1)
            self.path.chmod(0o600)
            os.link(self.path, alternate)
            invoke(self, "status", code=1)
            self.path.unlink()
            self.path.symlink_to(alternate)
            invoke(self, "status", code=1)
            self.path.unlink()
            os.mkfifo(self.path, 0o600)
            invoke(self, "status", code=1)
            connect.assert_not_called()
