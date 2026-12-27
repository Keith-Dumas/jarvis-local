"""Shared chat with fake PCs and a real pipe. No model, user data or network."""

import fcntl
import hashlib
import json
import os
import resource
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from test_qwen_warm import WarmWebFixture

from jarvis import shared_chat as sc

START = {"messages": [{"role": "user", "content": "Hello\n/quit"}], "confirmed": True}


class SharedTests(unittest.TestCase):
    def setUp(self):
        self.gate = threading.Event()
        self.app = NS(
            active=None,
            loading=None,
            lock=threading.Lock(),
            learning=Mock(),
            warm=Mock(),
            team=NS(
                lock=threading.Lock(),
                closed=False,
                running=None,
                remote_access=lambda: self.gate,
                registry=Mock(),
                remote_paused=False,
            ),
            approvals=NS(lock=threading.Lock(), pending=False),
            compute=NS(
                home=None,
                closed=threading.Event(),
                lock=threading.Lock(),
                switching=None,
                workers={},
                cache={},
                pool=NS(active_device=lambda: None),
            ),
        )
        self.app.team.registry._health.return_value = {"online": True}
        self.chat = sc.SharedChat(self.app)
        self.pair = NS(agent={"id": "pc"})
        self.binding = sc._Binding(None, "pc", "rev", (), (), 0)
        self.config = self.enterContext(patch.object(sc, "_binding", return_value=self.binding))
        self.enterContext(patch.object(sc.compute_roles, "_interlock", return_value=nullcontext()))
        self.enterContext(patch.object(sc.compute_roles, "_current", return_value=self.pair))
        self.change = self.enterContext(patch.object(sc.compute_roles, "_change_service"))
        self.process = self.enterContext(patch.object(sc, "_process", side_effect=self.pipe))
        self.addCleanup(self.chat.shutdown)
        self.actions = []
        self.stages = ["worker1", "worker2", "connected"]
        self.broken = False

    def test_only_verified_bridge_advertises_reasoning_control(self):
        self.assertNotIn("reasoning_control", self.chat.handle("status", {}))
        self.config.return_value = replace(self.binding, reasoning_control=True)
        self.assertIs(self.chat.handle("status", {})["reasoning_control"], True)
        self.config.side_effect = sc._Unavailable("Not available")
        self.assertNotIn("reasoning_control", self.chat.handle("status", {}))

    def test_shutdown_joins_role_thread_outside_lock(self):
        thread = Mock()
        seen = []

        def join():
            seen.append((self.app.lock.locked(), self.chat.stop.is_set(), self.chat.closed))

        thread.join.side_effect = join
        self.chat.thread = thread
        self.addCleanup(setattr, self.chat, "thread", None)
        self.chat.shutdown()
        self.assertEqual(seen, [(False, True, True)])
        thread.join.assert_called_once_with()

    @contextmanager
    def pipe(self, folder):
        r1, w1 = os.pipe()
        r2, w2 = os.pipe()
        with os.fdopen(w1, "wb", 0) as request, os.fdopen(r2, "rb", 0) as response:

            def worker():
                with os.fdopen(r1, "rb") as rx, os.fdopen(w2, "wb", 0) as tx:

                    def emit(stage, **extra):
                        tx.write(json.dumps(dict(stage=stage, **extra)).encode() + b"\n")

                    try:
                        for stage in self.stages:
                            emit(stage)
                        if "connected" not in self.stages:
                            return
                        for raw in rx:
                            event = json.loads(raw)
                            self.actions.append(event)
                            if event == "continue":
                                emit("loading")
                                emit("ready")
                            elif self.broken:
                                tx.write(b"private internal detail\n")
                                return
                            else:
                                emit("answer", answer="Reply to " + event[-1]["content"])
                    except BrokenPipeError:
                        pass

            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            try:
                yield NS(stdin=request, stdout=response)
            finally:
                request.close()
                thread.join(2)

    def wait(self, job, state):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            row = self.chat.handle("status", {"id": job["id"]})
            if row["state"] == state:
                return row
            time.sleep(0.01)
        self.fail(row)

    def test_power_change_serializes_shared_launch_but_ordinary_checks_do_not(self):
        self.app.team.inventory = NS(powering="worker")
        with self.assertRaises(ValueError):
            self.chat.handle("ask", START)
        self.assertFalse(self.chat.busy())
        self.change.assert_not_called()
        self.app.team.inventory.powering = None
        job = self.chat.handle("ask", START)
        self.wait(job, "ready")
        self.chat.handle("close", {"id": job["id"]})
        self.wait(job, "idle")

    def test_one_load_followup_and_close(self):
        first = self.chat.handle("ask", START)
        self.assertTrue(self.chat.busy())
        self.assertEqual(self.app.active, "shared-chat")
        answer = self.wait(first, "ready")["answer"]
        self.assertEqual(answer, "Reply to Hello\n/quit")
        self.assertEqual(self.actions, ["continue", START["messages"]])
        public = self.chat.handle("status", {})
        self.assertFalse(public["answer"] or public["id"])
        with self.assertRaises(ValueError):
            self.chat.handle("ask", START)
        messages = [
            *START["messages"],
            dict(role="assistant", content=answer),
            dict(role="user", content="2"),
        ]
        second = self.chat.handle("ask", dict(id=first["id"], messages=messages))
        self.assertNotEqual(first["id"], second["id"])
        with self.assertRaises(ValueError):
            self.chat.handle("close", dict(id=first["id"]))
        self.assertEqual(self.wait(second, "ready")["answer"], "Reply to 2")
        self.assertEqual(self.actions[-1], messages)
        self.process.assert_called_once()
        self.app.warm.drop.assert_called_once()
        self.chat.handle("close", dict(id=second["id"]))
        self.assertFalse(self.wait(second, "idle")["answer"])
        self.assertFalse(self.chat.busy())
        self.assertIsNone(self.app.active)
        self.assertIsNone(self.app.compute.switching)
        self.assertEqual([c.args[-1] for c in self.change.call_args_list], ["compute", "ai"])

    def test_checks_model_after_service_start(self):
        health = self.app.team.registry._health
        health.side_effect = [{"online": False}, {"online": True}]
        job = self.chat.handle("ask", START)
        self.wait(job, "ready")
        self.chat.handle("close", {"id": job["id"]})
        self.wait(job, "idle")
        self.assertEqual(health.call_count, 2)
        self.assertEqual(self.change.call_count, 2)
        self.assertFalse(self.chat.busy())

    def test_worker_pipes_above_select_descriptor_limit(self):
        if 0 < resource.getrlimit(resource.RLIMIT_NOFILE)[0] <= 1025:
            self.skipTest("Requires two file descriptors above 1023")

        @contextmanager
        def high_pipes(folder):
            with (
                self.pipe(folder) as streams,
                os.fdopen(fcntl.fcntl(streams.stdin, fcntl.F_DUPFD_CLOEXEC, 1024), "wb", 0) as tx,
                os.fdopen(fcntl.fcntl(streams.stdout, fcntl.F_DUPFD_CLOEXEC, 1024), "rb", 0) as rx,
            ):
                yield NS(stdin=tx, stdout=rx)

        self.process.side_effect = high_pipes
        job = self.chat.handle("ask", START)
        self.assertEqual(self.wait(job, "ready")["answer"], "Reply to Hello\n/quit")
        self.chat.handle("close", {"id": job["id"]})
        self.wait(job, "idle")

    def test_bad_login_before_any_unload(self):
        self.stages = ["worker1", "worker2"]
        result = self.wait(self.chat.handle("ask", START), "error")
        self.assertIn("CPU PC", result["error"])
        self.change.assert_not_called()
        self.app.warm.drop.assert_not_called()
        self.assertIsNone(self.app.active)

    def test_disconnect_restores_and_next_session_works(self):
        self.broken = True
        result = self.wait(self.chat.handle("ask", START), "error")
        self.assertNotIn("private internal", str(result))
        self.assertIsNone(self.app.active)
        self.assertEqual(self.change.call_args.args[-1], "ai")
        self.broken = False
        second = self.chat.handle("ask", START)
        self.wait(second, "ready")
        self.chat.handle("cancel", dict(id=second["id"]))
        self.wait(second, "idle")
        self.assertEqual(self.change.call_count, 4)

    def test_gate_revokes_idle_session(self):
        job = self.chat.handle("ask", START)
        self.wait(job, "ready")
        self.gate.set()
        result = self.wait(job, "error")
        self.assertFalse(result["answer"])
        self.assertIsNone(self.app.active)

    def test_restore_failure_is_reported(self):
        self.change.side_effect = [None, ValueError("sensitive")]
        job = self.chat.handle("ask", START)
        self.wait(job, "ready")
        self.chat.handle("close", dict(id=job["id"]))
        result = self.wait(job, "error")
        self.assertIn("Retry AI", result["error"])
        self.assertNotIn("sensitive", str(result))
        self.assertIsNone(self.app.compute.switching)

    def test_idle_expires(self):
        with patch.object(sc, "_IDLE", 0.05):
            job = self.chat.handle("ask", START)
            self.assertIn("idle", self.wait(job, "error")["error"])
        self.assertFalse(self.chat.answer)
        self.assertIsNone(self.app.active)

    def test_reject_busy_or_pending(self):
        for obj, field in (
            (self.app, "active"),
            (self.app, "loading"),
            (self.app.team, "running"),
            (self.app.approvals, "pending"),
        ):
            with patch.object(obj, field, True), self.assertRaises(ValueError):
                self.chat.handle("ask", START)
        self.process.assert_not_called()

    def test_reject_changed_lease(self):
        job = self.chat.handle("ask", START)
        self.wait(job, "ready")
        self.config.return_value = sc._Binding(None, "different", "rev", (), (), 0)
        with self.assertRaises(ValueError):
            self.chat.handle("ask", dict(id=job["id"], messages=START["messages"]))

    def test_bad_input_never_starts(self):
        bad = [
            {},
            {"messages": START["messages"]},
            dict(START, confirmed=1),
            dict(START, target="host"),
            dict(START, password="untrusted"),
            dict(START, id="a"),
            dict(START, messages=[]),
            dict(START, messages=[dict(role="system", content="no")]),
            dict(START, messages=[dict(role="user", content="\ud800")]),
            dict(START, messages=[dict(role="user", content="a" * 24001)]),
            dict(START, messages=[dict(role="user", content="bad\0")]),
        ]
        for body in bad:
            with self.assertRaises(ValueError):
                self.chat.handle("ask", body)
        self.process.assert_not_called()

    def test_thread_start_failure_releases(self):
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("hidden")):
            with self.assertRaisesRegex(ValueError, "Could not start"):
                self.chat.handle("ask", START)
        self.assertFalse(self.chat.busy())
        self.assertIsNone(self.app.active)


class RouteTests(unittest.TestCase):
    def test_forbidden_paths_and_bounded_body(self):
        handler = Mock()
        path = "/api/shared-chat/status"
        handler.path = path
        handler.agent_client = True
        with self.assertRaises(PermissionError):
            sc.route(handler, "POST", path)
        handler.agent_client = False
        with self.assertRaises(PermissionError):
            sc.route(handler, "GET", path)
        handler.path = path + "?id=abc"
        with self.assertRaises(PermissionError):
            sc.route(handler, "POST", path)
        handler._body.assert_not_called()
        handler.path = path
        self.assertTrue(sc.route(handler, "POST", path))
        handler._body.assert_called_once_with(maximum=1024)
        self.assertFalse(sc.route(handler, "POST", "/api/status"))

    def test_without_private_launcher(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(Path, "home", return_value=Path(folder)),
        ):
            app = NS(
                agent=NS(settings=NS(home=Path(folder) / ".local/share/jarvis")),
                lock=threading.Lock(),
            )
            chat = sc.SharedChat(app)
            self.assertFalse(chat.handle("status", {})["available"])
            with self.assertRaises(ValueError):
                chat.handle("ask", START)


class BindingTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=root))
        self.enterContext(patch.object(sc.qwen4, "assets", return_value=True))
        home = root / ".local/share/jarvis"
        self.folder = home.parent / "jarvis-shared/session.private35"
        self.folder.parent.mkdir(mode=0o700, parents=True)
        self.folder.mkdir(mode=0o700)
        self.files = {name: b"synthetic test" for name in sc._FILES}
        self.workers = {key: [key + "@127.0.0.1"] for key in ("demo", "test")}
        self.files["web.json"] = json.dumps(
            dict(
                role="demo",
                workers=self.workers,
                version=1,
                sha256={
                    name: hashlib.sha256(data).hexdigest() for name, data in self.files.items()
                },
            )
        ).encode()
        for name, data in self.files.items():
            path = self.folder / name
            path.write_bytes(data)
            path.chmod(0o600)
        self.registry = Mock()
        self.registry._read.side_effect = lambda name, with_stamp: (
            dict(id=name, target=self.workers[name][0], enabled=True, expires=time.time() + 4000),
            (),
        )
        self.registry._reservation.return_value = None
        self.app = NS(
            agent=NS(settings=NS(home=home)),
            team=NS(remote_paused=False, registry=self.registry),
            compute=NS(home=None),
            lock=threading.Lock(),
        )
        self.chat = sc.SharedChat(self.app)
        self.pair = NS(mode="ai", revision="v1", agent={"id": "demo"}, expires=time.time() + 4000)
        self.enterContext(patch.object(sc.compute_roles, "_pair", return_value=self.pair))
        self.route = self.enterContext(
            patch.object(sc.compute_nodes, "ssh_target", side_effect=lambda home, target: [target])
        )

    def test_unavailable_on_tamper(self):
        self.assertTrue(self.chat.handle("status", {})["available"])
        helper = self.folder / "web_bridge.py"
        helper.write_text("changed")
        self.assertFalse(self.chat.handle("status", {})["available"])
        helper.write_bytes(self.files[helper.name])
        helper.chmod(0o644)
        self.assertFalse(self.chat.handle("status", {})["available"])

    def test_registered_target_must_match_and_role_current(self):
        self.assertTrue(self.chat.handle("status", {})["available"])
        with patch.object(self.pair, "mode", "compute"):
            self.assertFalse(self.chat.handle("status", {})["available"])
        with patch.object(self.pair, "expires", time.time() + 20):
            self.assertFalse(self.chat.handle("status", {})["available"])
        with patch.object(self.app.team, "remote_paused", True):
            self.assertFalse(self.chat.handle("status", {})["available"])
        self.route.side_effect = lambda home, target: ["changed"]
        self.assertFalse(self.chat.handle("status", {})["available"])
        with self.assertRaises(ValueError):
            self.chat.handle("ask", START)


class SharedRouteIntegration(WarmWebFixture):
    def test_browser_only_no_credentials_or_actions_in_body(self):
        base = "/api/shared-chat/"
        for action, body, code, headers in [
            ("status", None, 403, {}),
            ("status", {}, 403, {"Authorization": "Bearer " + self.app.agent_token}),
            ("status", {}, 403, {"Origin": "https://unrelated.invalid"}),
            ("status?query", {}, 403, {}),
            ("ask", dict(START, token="must stay private"), 400, {}),
            ("status", {"id": "x" * 1200}, 400, {}),
            ("unknown", {}, 400, {}),
            ("close", {}, 400, {}),
            ("ask", START, 400, {}),
            ("status", {}, 200, {}),
        ]:
            with self.subTest(action=action, code=code):
                status, raw, _ = self.request(base + action, body, headers=headers)
                self.assertEqual(status, code, raw)
                self.assertNotIn(b"must stay private", raw)
        self.assertIsNone(self.app.active)
