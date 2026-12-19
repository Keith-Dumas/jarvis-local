"""Offline checks for independent workers and the retired RPC boundary."""

import json
import os
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_qwen_warm

from jarvis import agent_nodes, coder, compute_metrics, nodes, qwen4
from jarvis.projects import ProjectService
from jarvis.streaming import Cancelled

WORKER = dict(
    gpu="Example gpu",
    ram_available_mib=13000,
    ram_total_mib=15361,
    vram_used_mib=100,
    vram_total_mib=6144,
    worker_mib=200,
    cpu_percent=6.3,
    gpu_percent=10,
)
ONLINE = dict(configured=True, online=True, worker=WORKER, reason="")
OFFLINE = dict(ONLINE, online=False, worker=None)


class NodeTests(unittest.TestCase):
    def test_no_probe_for_disposable_library(self):
        with patch.object(nodes, "_listener", side_effect=AssertionError):
            self.assertFalse(nodes.status(SimpleNamespace(home=Path("/example")))["configured"])

    @patch.object(nodes, "_configured", return_value=True)
    @patch.object(nodes, "_listener", return_value=True)
    @patch.object(nodes, "_private")
    def test_missing_stale_or_malformed_heartbeat(self, read, listener, config):
        valid = dict(worker=dict(WORKER, secret="omit"), time=time.monotonic(), pid=os.getpid())
        read.return_value = json.dumps(valid)
        self.assertEqual(nodes.status(None), ONLINE)
        for data in (
            [],
            None,
            {},
            dict(valid, time=time.monotonic() - 20),
            dict(valid, worker=None),
            dict(valid, worker=dict(WORKER, ram_total_mib=-1)),
            dict(valid, worker=dict(WORKER, gpu_percent=float("nan"))),
        ):
            read.return_value = json.dumps(data)
            self.assertFalse(nodes.status(None)["online"])
        read.return_value = json.dumps(valid)
        listener.return_value = False
        self.assertFalse(nodes.status(None)["online"])

    def test_reject_unsupported_dispatch(self):
        args = qwen4.server_args("r", "m", "s", 65536, mtp=True)
        with self.assertRaises(ValueError):
            nodes.split_args(args)
        args = qwen4.server_args("r", "m", "s", 32768, cpu=True)
        with self.assertRaises(ValueError):
            nodes.split_args(args)
        self.assertNotIn(coder.MODEL, qwen4.CHECKPOINTS)

        args = qwen4.server_args("r", "m", "s", 32768)
        with self.assertRaises(ValueError):
            nodes.split_args([*args, "--lora", "adapter.gguf"])
        self.assertNotIn("--rpc", args)

    def test_untrusted_targets_and_unavailable_keys_do_not_start_ssh(self):
        for target in (
            "127.0.0.1",
            "u@127.0.0.1",
            "u@1.1.1.1",
            "u@example.org",
            "u@192.168.0.12 -p 999",
            "u@169.254.169.254",
        ):
            with self.subTest(target=target), self.assertRaises(ValueError):
                agent_nodes.check_target(target)
        with patch.object(agent_nodes.subprocess, "Popen", side_effect=AssertionError):
            for item in (dict(enabled=False), dict(enabled=True, expires=0)):
                with self.assertRaises(ValueError):
                    agent_nodes.exchange(None, item, {}, threading.Event(), 1)
            cancelled = threading.Event()
            cancelled.set()
            with self.assertRaises(Cancelled):
                agent_nodes.exchange(
                    None, dict(enabled=True, expires=time.time() + 60), {}, cancelled, 1
                )

    def test_partial_unverified_or_changed_is_unavailable(self):
        from tempfile import TemporaryDirectory

        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, JARVIS_QWEN4_HOME=tmp),
            patch.object(coder, "SIZE", 24),
        ):
            root = coder.directory()
            root.mkdir(parents=True, mode=0o700)
            runner = Path(tmp) / "runtime/llama-server"
            runner.parent.mkdir()
            runner.touch(mode=0o700)
            path = root / coder.NAME
            path.touch(mode=0o600)
            path.write_bytes(b"x" * 24)
            self.assertIsNone(coder.assets())
            receipt = root / "provenance.json"
            receipt.touch(mode=0o600)
            manifest = coder.provenance(path.stat().st_mtime_ns)
            receipt.write_text(json.dumps(dict(manifest, sha256="wrong")))
            self.assertIsNone(coder.assets())
            receipt.write_text(json.dumps(manifest))
            self.assertEqual(coder.assets(), (runner, path))
            path.write_bytes(b"changed")
            self.assertIsNone(coder.assets())


class NodeWebTests(test_qwen_warm.WarmWebFixture):
    """Real loopback web API and local fake runner, with a synthetic SSH boundary."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(coder, "assets", return_value=None))
        self.enterContext(patch.object(coder, "download_status", return_value=None))
        self.enterContext(patch.object(nodes, "status", side_effect=AssertionError))
        self.enterContext(patch.object(nodes, "split_args", side_effect=AssertionError))
        self.item = dict(
            id="peer",
            target="fixture@192.168.0.5",
            label="Test peer",
            profile="nine",
            expires=int(time.time()) + 3600,
            enabled=True,
        )
        self.health = dict(
            version=1,
            model=agent_nodes.PROFILES["nine"],
            profile="nine",
            expires=self.item["expires"],
            capabilities=["coding", "review"],
        )
        self.sent = []
        self.exchange = self.enterContext(
            patch.object(agent_nodes, "exchange", side_effect=self.worker)
        )
        self.registry = self.app.team.registry
        self.registry.root.mkdir(mode=0o700)
        self.key = self.registry.root / "peer.key"
        self.key.touch(mode=0o600)
        agent_nodes.save(self.registry.root, self.item)
        self.task = dict(mode="delegate", agents=["peer"], prompt="Review this synthetic function.")

    def worker(self, root, item, request, cancel, timeout):
        if request == {"type": "health"}:
            return self.health, 20, 100
        self.sent.append(request)
        return {"answer": "Sample repair", "tokens_per_second": 21.4}, 203, 72

    def wait_job(self, job, *, client=False):
        headers = {"Authorization": "Bearer " + self.app.agent_token} if client else {}
        until = time.monotonic() + 5
        while time.monotonic() < until:
            status, raw, _ = self.request("/api/agents/job?id=" + job["id"], headers=headers)
            self.assertEqual(status, 200, raw)
            data = json.loads(raw)
            if data["status"] != "running" and self.app.team.running is None:
                return data
            time.sleep(0.01)
        self.fail("Agent job did not settle")

    def test_monitor_is_authenticated_and_cannot_revive_rpc(self):
        self.assertEqual(self.request("/api/compute", headers={"Authorization": ""})[0], 403)
        with patch.object(compute_metrics, "snapshot", side_effect=OSError):
            hub = self.api("compute")
        self.assertNotIn("peer", [device["id"] for device in hub["devices"]])
        self.assertFalse(hub["trial"]["eligible"])
        self.api("compute", {"mode": "shared"}, 400)
        self.assertEqual(self.request("/api/agents", headers={"Authorization": ""})[0], 403)
        self.api("model-load", dict(self.model, endpoint="other"), 400)
        self.api("agents/run", dict(self.task, endpoint="other"), 400)
        self.exchange.assert_not_called()
        view = self.api("agents")
        self.assertTrue(next(r for r in view["agents"] if r["id"] == "peer")["online"])
        self.assertNotIn(self.item["target"], json.dumps(view))
        self.assertNotIn("peer.key", json.dumps(view))
        self.assertFalse(self.sent)
        self.assertFalse((self.root / "launch.json").exists())

    def test_bad_health_never_delegates(self):
        valid = self.health
        for fields in (
            {"version": 2},
            {"profile": "coder"},
            {"model": "other"},
            {"expires": 0},
            {"capabilities": ["shell"]},
            {"capabilities": []},
        ):
            with self.subTest(fields=fields):
                self.health = dict(valid, **fields)
                self.assertFalse(self.registry.probe(self.item, fresh=True)["online"])
                self.api("agents/run", self.task, 400)
        self.assertFalse(self.sent)
        self.assertFalse((self.root / "launch.json").exists())

    def test_registration_permissions_pause_and_expiry(self):
        self.api("agents/configure", dict(agent="peer", enabled=False))
        self.api("agents/run", self.task, 400)
        self.exchange.assert_not_called()
        self.api("agents/configure", dict(agent="peer", enabled=True))
        # An explicit enable verifies the worker once. Paused, unsafe and
        # expired registrations must not generate any traffic.
        self.exchange.assert_called_once()
        self.assertEqual(self.exchange.call_args.args[2], {"type": "health"})
        self.assertFalse(self.sent)
        self.exchange.reset_mock()
        self.key.chmod(0o644)
        self.api("agents/run", self.task, 400)
        self.key.chmod(0o600)
        agent_nodes.save(self.registry.root, dict(self.item, expires=1))
        self.api("agents/configure", dict(agent="peer", enabled=True), 400)
        self.api("agents/run", self.task, 400)
        self.exchange.assert_not_called()

    def test_existing_model_stays_local_and_warm_across_delegation(self):
        with self.db.connect() as c:
            c.execute("insert or replace into app_settings values('compute_profile','shared')")
        launch = self.launch()
        self.assertNotIn("--rpc", launch["args"])
        result = self.wait_job(self.api("agents/run", self.task, 202))
        self.assertEqual(result["answer"], "Sample repair")
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["results"][0]["tokens_per_second"], 21.4)
        self.assertEqual(
            self.sent,
            [dict(type="ask", prompt=self.task["prompt"], limit=agent_nodes.LEGACY_DRAFT_TOKENS)],
        )
        self.assertEqual(result["results"][0]["token_limit"], agent_nodes.LEGACY_DRAFT_TOKENS)
        self.assertFalse((self.root / "incoming.json").exists())
        self.assertEqual(self.ready()["name"], qwen4.ABLITERATED_MODEL)
        self.assertEqual(self.launch()["pid"], launch["pid"])
        self.api("model-unload", self.model)
        self.assertIsNone(self.ready())

    def test_offline_and_disconnected_worker_no_implicit_switch_or_replay(self):
        def disconnect(*args):
            if args[2]["type"] == "ask":
                raise OSError("disconnected")
            return self.worker(*args)

        self.exchange.side_effect = disconnect
        failed = self.wait_job(self.api("agents/run", self.task, 202))
        self.assertEqual(failed["status"], "error")
        self.assertFalse(failed["answer"])
        self.assertEqual(self.exchange.call_count, 2)  # Health and exactly one task.
        self.exchange.side_effect = OSError("offline")
        self.api("agents/run", self.task, 400)
        self.assertEqual(self.exchange.call_count, 3)  # A fresh health check after the failure.
        self.assertFalse((self.root / "launch.json").exists())
        self.exchange.side_effect = self.worker
        self.assertTrue(self.registry.probe(self.item, fresh=True)["online"])
        self.assertFalse(self.sent)
        result = self.wait_job(self.api("agents/run", self.task, 202))
        self.assertEqual(result["status"], "done")
        self.assertEqual(len(self.sent), 1)

    def test_benchmark_only_model_rejected_even_in_project_chats(self):
        projects = ProjectService(self.db)
        pid = projects.create("Sample")
        chat = projects.new_conversation(pid, "Private")
        with patch.object(self.agent, "ask", side_effect=AssertionError):
            for model in (coder.MODEL, coder.MODEL.removesuffix(":latest")):
                self.api("model-load", dict(model=model), 400)
                for scope in ({}, {"project_id": pid}, {"conversation_id": chat}):
                    self.api("chat", dict(prompt="code", model=model, **scope), 400)
        with self.db.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0], 1)
        self.exchange.assert_not_called()
        self.assertFalse((self.root / "launch.json").exists())

    def test_project_context_and_credentials_stay_private(self):
        projects = ProjectService(self.db)
        pid = projects.create("Private project")
        chat = projects.new_conversation(pid, "Private")
        for extra in (dict(conversation_id=chat), dict(project_id=pid), dict(model=coder.MODEL)):
            self.api("agents/run", dict(self.task, **extra), 400)
        for secret in (self.app.token, self.app.agent_token):
            self.api("agents/run", dict(self.task, prompt="prefix " + secret), 400)
        self.exchange.assert_not_called()

    def test_local_capacity_and_failures_do_not_trigger_remote_work(self):
        solo = dict(mode="solo", agents=[], prompt="Independent local answer")
        with patch.object(qwen4, "memory_snapshot", return_value={"available_gib": 1}):
            result = self.wait_job(self.api("agents/run", solo, 202))
            self.assertEqual(result["status"], "error")
            self.assertIn("RAM", result["error"])
            self.assertFalse((self.root / "launch.json").exists())
        for failure, outcome in [
            (Cancelled("cancelled"), "cancelled"),
            (qwen4.StreamError("failed"), "error"),
        ]:
            with patch.object(qwen4, "_wait_ready", side_effect=failure) as wait:
                result = self.wait_job(self.api("agents/run", solo, 202))
                self.assertEqual(result["status"], outcome)
                wait.assert_called_once()
        self.exchange.assert_not_called()
        self.assertFalse((self.root / "incoming.json").exists())

    def test_excessive_or_ambiguous_task_rejected_before_any_inference(self):
        for bad in (
            dict(prompt="x" * 12001),
            dict(prompt=" "),
            dict(mode="shared"),
            dict(mode="solo"),
            dict(agents=[]),
            dict(agents=["peer", "peer"]),
            dict(agents=["peer"] * 5),
            dict(allow_tools=1),
        ):
            self.api("agents/run", dict(self.task, **bad), 400)
        self.exchange.assert_not_called()
        self.assertFalse((self.root / "launch.json").exists())

    def test_codex_agent_scope_and_job_isolation(self):
        auth = {"Authorization": "Bearer " + self.app.agent_token}
        for path, data in (
            ("model-load", self.model),
            ("agents/configure", dict(agent="peer", enabled=False)),
            ("agents/decision", dict(id="ignored", request_id="test", approve=True)),
            ("conversations", None),
        ):
            self.assertEqual(self.request("/api/" + path, data, auth)[0], 403)
        self.assertEqual(
            self.request("/api/agents/run", dict(self.task, allow_tools=True), auth)[0], 400
        )
        self.exchange.assert_not_called()
        code, raw, _ = self.request("/api/agents/run", self.task, auth)
        self.assertEqual(code, 202)
        client = json.loads(raw)
        self.assertEqual(self.wait_job(client, client=True)["requests"], [])
        self.api("agents/job?id=" + client["id"], status=400)
        self.api("agents/cancel", client, 400)
        browser = self.api("agents/run", self.task, 202)
        self.assertEqual(self.wait_job(browser)["status"], "done")
        self.assertEqual(self.request("/api/agents/job?id=" + browser["id"], headers=auth)[0], 400)
        self.assertEqual(self.request("/api/agents/cancel", browser, auth)[0], 400)
        self.assertEqual(self.wait_job(client, client=True)["status"], "done")

    def test_parallel_and_review_share_only_the_intended_inputs(self):
        for mode in ("parallel", "review"):
            result = self.wait_job(self.api("agents/run", dict(self.task, mode=mode), 202))
            self.assertEqual(result["status"], "done")
            self.assertEqual(
                {r["agent"] for r in result["results"]}, {"synthesis", "peer", "local"}
            )
            task = self.sent[-1]["prompt"]
            if mode == "parallel":
                self.assertEqual(task, self.task["prompt"])
            else:
                self.assertIn(self.task["prompt"], task)
                self.assertIn('"Cedar"', task)
            incoming = json.loads((self.root / "incoming.json").read_text())
            self.assertNotIn("tools", incoming)
            self.assertIn("Sample repair", incoming["messages"][-1]["content"])
            self.assertIn("Cedar", incoming["messages"][-1]["content"])
        self.assertEqual(len(self.sent), 2)

    def test_cancellation_blocks_late_reply_and_proposals(self):
        waiting = threading.Event()

        def late_worker(*args):
            if args[2]["type"] == "ask":
                waiting.set()
                args[3].wait(3)
                return dict(answer='{"request":{"name":"list_files","arguments":{}}}'), 100, 100
            return self.worker(*args)

        self.exchange.side_effect = late_worker
        job = self.api("agents/run", dict(self.task, allow_tools=True), 202)
        self.assertTrue(waiting.wait(1))
        self.api("agents/run", self.task, 400)
        self.api("agents/configure", dict(agent="peer", enabled=False), 400)
        self.api("agents/cancel", job)
        result = self.wait_job(job)
        self.assertEqual(result["status"], "cancelled")
        self.assertFalse(result["answer"])
        self.assertEqual(result["requests"], [])
        self.assertEqual(self.exchange.call_count, 2)
