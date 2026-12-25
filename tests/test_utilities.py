"""No network, live registrations, real documents, or model calls."""

import hashlib
import json
import os
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import test_compute
import test_qwen_warm

from jarvis import compute_nodes, document_audit, utilities, utility_runner

SAMPLE = b'{"prompt":"private content","response":"fixture"}\n\n{broken}\n'
DOC = "unpublished.jsonl"
PROFILES = ["document-audit"]


class UtilityWebTests(test_qwen_warm.WarmWebFixture):
    def setUp(self):
        super().setUp()
        self.service = self.app.utilities
        self.source = self.workspace / DOC
        self.source.write_bytes(SAMPLE)
        self.peer = test_compute.add_worker(self.service.root, profiles=PROFILES)
        self.folder = self.service.root / "devices" / "cedar"
        # Make every unmocked remote attempt a hard failure before Popen.
        self.remote = self.enterContext(
            patch.object(utility_runner, "_remote_command", side_effect=AssertionError)
        )

    def preview(self, device="local", path=DOC, status=200):
        return self.api("utilities", dict(action="preview", device=device, path=path), status)

    def start(self, t, status=200):
        return self.api("utilities", dict(action="run", id=t["id"], confirmed=True), status)

    def finish(self):
        self.service.worker.join(4)
        self.assertFalse(self.service.worker.is_alive())
        return self.api("utilities")["job"]

    def test_anonymous_and_agent_credentials_denied(self):
        for value in ("", "Bearer " + self.app.agent_token):
            for body in (None, dict(action="preview", path=DOC, device="local")):
                self.assertEqual(
                    self.request("/api/utilities", body, {"Authorization": value})[0], 403
                )
        self.api("utilities?x=1", status=403)
        for bad in (
            {"action": "run"},
            {"action": []},
            {"action": "send"},
            {"action": "preview", "device": "cedar", "path": DOC, "target": "other"},
        ):
            self.api("utilities", bad, 400)
        for asset in ("utilities.js", "utilities.css"):
            self.assertEqual(self.request("/" + asset)[0], 200)

    def test_local_execution_while_remote_stopped_private_audit_and_no_retained_data(self):
        self.app.compute.change("stop")
        self.app.team.pause_remote(True)
        status = self.api("utilities")
        self.assertTrue(status["stopped"] and status["remote_paused"])
        self.assertEqual([d["state"] for d in status["devices"]], ["ready", "blocked"])
        t = self.preview()
        self.assertIsNone(self.service.job)
        self.assertNotIn(SAMPLE, self.service.ticket.values())
        self.assertEqual(t["sha256"], hashlib.sha256(SAMPLE).hexdigest())
        self.start(t)
        job = self.finish()
        self.assertEqual(job["state"], "done")
        self.assertEqual(job["report"], document_audit.inspect_text(SAMPLE, "jsonl"))
        self.assertEqual(job["report"]["examples"], 1)
        self.assertEqual(job["report"]["invalid_json"], 1)
        self.assertIsNone(self.service.ticket)
        self.assertEqual(self.source.read_bytes(), SAMPLE)
        self.assertEqual(list(self.workspace.iterdir()), [self.source])
        audit = json.dumps(self.db.recent_audit(5))
        self.assertIn("document_check", audit)
        for secret in ("private content", DOC, self.peer["target"], self.peer["token"]):
            self.assertNotIn(secret, audit + json.dumps(job) + json.dumps(status))
        self.remote.assert_not_called()

    def test_local_text_and_empty(self):
        for content in ("", "one two\n\none two", "naïve café\n"):
            (self.workspace / "notes.md").write_text(content)
            self.start(self.preview(path="notes.md"))
            self.assertEqual(
                self.finish()["report"], document_audit.inspect_text(content.encode(), "text")
            )

    def test_preview_never_dispatches_and_confirmation_is_single_use(self):
        with patch.object(utility_runner, "run", return_value={}) as worker:
            old = self.preview("cedar")
            fresh = self.preview()
            self.start(old, 400)
            for value in (False, 1, "yes", None):
                self.api("utilities", dict(action="run", id=fresh["id"], confirmed=value), 400)
            self.api(
                "utilities", dict(action="run", id=fresh["id"], confirmed=True, device="cedar"), 400
            )
            self.service.ticket["until"] = 0
            self.start(fresh, 400)
            worker.assert_not_called()
            token = self.preview("cedar")
            self.start(token)
            self.finish()
            self.start(token, 400)
            worker.assert_called_once()
            self.assertEqual(worker.call_args.args[1], SAMPLE)
            self.assertEqual(worker.call_args.args[4][0]["id"], "cedar")

    def test_only_bounded_regular_workspace_text(self):
        path = self.workspace
        (path / "other.txt").symlink_to(self.source)
        (path / ".hidden").mkdir()
        (path / ".hidden" / "two.txt").write_text("private")
        (path / "folder.txt").mkdir()
        (path / "not.txt").write_bytes(b"abc\x00data")
        (path / "huge.txt").touch()
        os.truncate(path / "huge.txt", document_audit.MAX_BYTES + 1)
        os.mkfifo(path / "fifo.txt")
        os.link(self.source, path / "duplicate.txt")
        for bad in (
            None,
            [],
            {},
            1,
            "",
            DOC,
            "other.txt",
            "not.txt",
            "huge.txt",
            "fifo.txt",
            "folder.txt",
            ".hidden/two.txt",
            "../escape.txt",
            str(self.source),
            "/private.txt",
            "x\0.txt",
            "x\u202e.txt",
            "x.png",
            "archive.zip",
        ):
            with self.subTest(bad=bad):
                self.preview(path=bad, status=400)
        self.remote.assert_not_called()

    def test_file_replacement_after_preview_does_not_send(self):
        token = self.preview("cedar")
        self.source.write_bytes(SAMPLE.replace(b"fixture", b"changed"))
        self.start(token, 400)
        self.source.write_bytes(SAMPLE)
        self.start(token, 400)
        self.remote.assert_not_called()

    def test_remote_grant_change_and_pause_restore_invalidate_ticket(self):
        t = self.preview("cedar")
        self.app.team.pause_remote(True)
        self.preview("cedar", status=400)
        self.app.team.pause_remote(False)
        self.start(t, 400)
        t = self.preview("cedar")
        self.app.team.pause_remote(True)
        self.app.team.pause_remote(False)
        self.start(t, 400)
        t = self.preview("cedar")
        self.app.compute.change("stop")
        self.app.compute.change("reset")
        self.start(t, 400)
        t = self.preview("cedar")
        (self.folder / "key").write_bytes(b"replacement")
        self.start(t, 400)
        t = self.preview("cedar")
        self.peer.update(target="other@192.168.1.99")
        (self.folder / "device.json").write_text(json.dumps(self.peer))
        self.start(t, 400)
        self.remote.assert_not_called()

    def test_authorizations_and_no_credentials_in_snapshot(self):
        with self.assertRaises(ValueError):
            compute_nodes._load(self.service.root, "cedar")
        with patch.object(utilities.compute_dedicated, "reserved", return_value=True):
            self.preview("cedar", status=400)
        self.app.defense.isolated_here = True
        self.preview("cedar", status=400)
        self.app.defense.isolated_here = False
        self.agent.tools.policy = "read-only"
        self.preview("cedar", status=400)
        self.agent.tools.policy = "ask"
        (self.folder / "paused").touch(mode=0o600)
        self.assertEqual(self.api("utilities")["devices"][1]["state"], "paused")
        self.preview("cedar", status=400)
        (self.folder / "paused").unlink()
        self.peer["expires"] = 1
        (self.folder / "device.json").write_text(json.dumps(self.peer))
        self.assertEqual(self.api("utilities")["devices"][1]["state"], "expired")
        self.preview("cedar", status=400)
        for changes in (dict(profiles=["compression"]), dict(target="person@203.0.113.1")):
            item = dict(self.peer, expires=int(time.time()) + 99)
            item.update(changes)
            (self.folder / "device.json").write_text(json.dumps(item))
            self.assertEqual(len(self.api("utilities")["devices"]), 1)
            self.preview("cedar", status=400)
        self.remote.assert_not_called()

    def test_route_conflicts_block_only_remote_checks_before_dispatch(self):
        routes = self.service.root.parent / "ssh-routes.json"
        routes.touch(mode=0o600)
        for body in (
            '{"other@192.168.0.1":"192.168.0.2"}',
            '{"other@192.168.0.2":"192.168.0.1"}',
            '{"other@192.168.0.2":"8.8.8.8"}',
            "{",
        ):
            with self.subTest(body=body):
                routes.write_text(body)
                status = self.api("utilities")
                self.assertEqual([d["state"] for d in status["devices"]], ["ready", "blocked"])
                self.assertNotIn("192.168.", json.dumps(status))
                self.preview("cedar", status=400)
        self.start(self.preview())
        self.assertEqual(self.finish()["state"], "done")
        self.remote.assert_not_called()

    def test_preview_bound_to_one_route_and_stop_still_wins(self):
        ticket = self.preview("cedar")
        routes = self.service.root.parent / "ssh-routes.json"
        routes.touch(mode=0o600)
        mapping = {self.peer["target"]: "192.168.0.2"}
        routes.write_text(json.dumps(mapping))
        self.start(ticket, status=400)
        ticket = self.preview("cedar")
        self.assertNotIn("192.168.", repr(self.service.ticket))
        mapping[self.peer["target"]] = "192.168.0.3"
        routes.write_text(json.dumps(mapping))
        self.start(ticket, status=400)
        self.app.compute.change("stop")
        self.assertEqual(self.api("utilities")["devices"][1]["state"], "blocked")
        self.preview("cedar", status=400)
        self.app.compute.change("reset")
        self.assertEqual(self.api("utilities")["devices"][1]["state"], "ready")
        ticket = self.preview("cedar")
        mapping["other@10.0.0.2"] = "10.0.0.3"
        routes.write_text(json.dumps(mapping))
        with patch.object(utility_runner, "run", return_value={}) as run:
            self.start(ticket)
            self.assertEqual(self.finish()["state"], "done")
            run.assert_called_once()
            self.assertEqual(
                run.call_args.kwargs["expected_route"],
                utility_runner.route_digest(
                    compute_nodes.ssh_target(self.service.root.parent, self.peer["target"])
                ),
            )
        self.remote.assert_not_called()

    def test_fast_transfer_rechecks_expiry_before_writing(self):
        started = threading.Event()
        after_expiry = threading.Event()

        def transfer(*args, expected_route):
            self.assertIsNotNone(expected_route)
            check = args[-1]
            check()
            started.set()
            with patch.object(utilities.time, "time", return_value=self.peer["expires"]):
                check()
                after_expiry.set()

        with patch.object(utility_runner, "run", side_effect=transfer):
            self.start(self.preview("cedar"))
            self.assertEqual(self.finish()["state"], "cancelled")
        self.assertTrue(started.is_set())
        self.assertFalse(after_expiry.is_set())

    def test_parallel_confirm_dispatches_only_once(self):
        token = self.preview("cedar")
        with patch.object(utility_runner, "run", return_value={}) as dispatch:

            def submit(_):
                return self.request(
                    "/api/utilities", dict(action="run", id=token["id"], confirmed=True)
                )[0]

            with ThreadPoolExecutor(max_workers=3) as pool:
                self.assertEqual(sorted(pool.map(submit, range(3))), [200, 400, 400])
            self.finish()
            dispatch.assert_called_once()

    def test_rejected_reply_is_never_reflected_or_retried(self):
        with patch.object(utility_runner, "run", side_effect=ValueError("sensitive")) as dispatch:
            self.start(self.preview("cedar"))
            job = self.finish()
            self.assertEqual(job["state"], "failed")
            self.assertNotIn("sensitive", json.dumps(job))
            self.assertIsNone(job["report"])
            dispatch.assert_called_once()

    def test_cancel_remote_stop_and_shutdown_end_a_blocked_dispatch(self):
        def stall(*args, expected_route):
            self.assertIsNotNone(expected_route)
            started.set()
            for _ in range(600):
                args[-1]()
                time.sleep(0.005)
            raise AssertionError

        for action in ("cancel", "pause", "stop", "closed"):
            started = threading.Event()
            with (
                self.subTest(action=action),
                patch.object(utility_runner, "run", side_effect=stall),
            ):
                ticket = self.preview("cedar")
                self.start(ticket)
                self.assertTrue(started.wait(1))
                self.preview(status=400)
                self.api("utilities", dict(action="cancel", id="stale"), 400)
                if action == "cancel":
                    self.api("utilities", dict(action="cancel", id=ticket["id"]))
                elif action == "pause":
                    self.app.team.pause_remote(True)
                    self.app.team.pause_remote(False)
                elif action == "stop":
                    self.app.compute.change("stop")
                    self.app.compute.change("reset")
                else:
                    self.service.close()
                self.assertEqual(self.finish()["state"], "cancelled")


class PipeTests(unittest.TestCase):
    def test_last_moment_route_change_never_opens_pipe(self):
        root = Path("/unused/utilities")
        registration = dict(id="cedar", target="worker@192.168.0.99")
        approved = utility_runner.route_digest([registration["target"]])
        redirected = [
            "-oHostName=192.168.0.4",
            "-oHostKeyAlias=192.168.0.99",
            registration["target"],
        ]
        with (
            patch.object(compute_nodes, "ssh_target", return_value=redirected),
            patch.object(utility_runner, "_pipe") as pipe,
            self.assertRaisesRegex(ValueError, "route changed"),
        ):
            utility_runner.run(
                root,
                SAMPLE,
                "jsonl",
                hashlib.sha256(SAMPLE).hexdigest(),
                (registration, (), "cd" * 32),
                lambda: None,
                expected_route=approved,
            )
        pipe.assert_not_called()

    def test_stalled_writes_and_closed_output_have_a_deadline(self):
        for code in ("import time;time.sleep(3)", "import os,time;os.close(1);time.sleep(3)"):
            with self.subTest(code=code), patch.object(utility_runner, "TIMEOUT", 0.25):
                started = time.monotonic()
                with self.assertRaises((TimeoutError, ValueError)):
                    utility_runner._pipe(
                        [sys.executable, "-I", "-c", code], (b"x" * 2**20,), lambda: None
                    )
                self.assertLess(time.monotonic() - started, 2)

    def test_reject_surplus_and_duplicate_output(self):
        for text in ('{"num":1,"num":2}', "[" + "0," * 4096 + "0]", "not-json"):
            with self.subTest(length=len(text)), self.assertRaises(ValueError):
                utility_runner._pipe(
                    [sys.executable, "-I", "-c", f"print({text!r})"], (), lambda: None
                )

    def test_remote_wire_never_includes_file_path_or_command(self):
        registration = dict(id="cedar", target="worker@192.168.0.99")
        token = "cd" * 32
        digest = hashlib.sha256(SAMPLE).hexdigest()
        report = document_audit.inspect_text(SAMPLE, "jsonl")
        with patch.object(utility_runner, "_pipe", return_value=report) as pipe:
            self.assertEqual(
                utility_runner.run(
                    Path("/test"), SAMPLE, "jsonl", digest, (registration, (), token), lambda: None
                ),
                report,
            )
            cmd, parts, _ = pipe.call_args.args
            self.assertEqual(cmd[-1], registration["target"])
            self.assertNotIn(token, str(cmd))
            self.assertIn("-oStrictHostKeyChecking=yes", cmd)
            self.assertIn("-oIdentityAgent=none", cmd)
            self.assertEqual(parts[1], SAMPLE)
            self.assertEqual(
                set(json.loads(parts[0])), {"version", "size", "token", "sha256", "kind"}
            )
        for change in (dict(sha256="0" * 64), dict(text="leak"), dict(lines=True)):
            with (
                patch.object(utility_runner, "_pipe", return_value={**report, **change}),
                self.assertRaises(ValueError),
            ):
                utility_runner.run(
                    Path("/test"), SAMPLE, "jsonl", digest, (registration, (), token), lambda: None
                )
