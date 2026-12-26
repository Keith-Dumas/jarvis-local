"""Exercise the owner render endpoint without a real Studio service, model or image."""

import json
import struct
import threading
import time
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from test_qwen_warm import WarmWebFixture

from jarvis import frame_render

BASE = "/api/prompt-studio/"
IDEA = dict(model="lightning", prompt="A paper kite", negative="", width=768, height=768, count=2)
IMAGE = "Studio_0123456789abcdef_00001_.png"
SECOND = "Studio_0123456789abcdef_00002_.png"


class RenderTests(WarmWebFixture):
    def setUp(self):
        super().setUp()
        self.state = dict(status="running", progress=0.2, images=[])
        self.calls = []
        self.session = dict(version=1, token="a" * 64, busy=False)
        self.enterContext(patch.object(frame_render, "_POLL", 0.01))
        self.transport = self.enterContext(
            patch.object(frame_render, "_call", side_effect=self.call)
        )
        self.connection = self.enterContext(patch.object(frame_render, "_connection"))
        self.prepare = self.enterContext(patch("jarvis.prompt_studio.prepare_editor"))
        self.drop = self.enterContext(patch.object(self.app.warm, "drop"))
        self.release = self.enterContext(patch.object(frame_render, "release_idle"))

    def call(self, action, token=None, **body):
        self.calls.append((action, token, body))
        if action == "panel":
            return {"grant": "b" * 64}
        if action == "session":
            return self.session
        if action == "run":
            return dict(started=True)
        if action == "cancel":
            self.state = dict(self.state, status="cancelled")
            return dict(stopping=True)
        if action == "status":
            return self.state
        if action == "release":
            return dict(released=True)
        raise AssertionError(action)

    def post(self, path, data, expected=200, headers=None):
        code, raw, _ = self.request(BASE + path, data, headers=headers)
        self.assertEqual(code, expected, raw[:150])
        return json.loads(raw)

    def wait(self, ticket, status):
        for _ in range(80):
            result = self.post("render-status", ticket)
            if result["status"] == status:
                return result
            time.sleep(0.02)
        self.fail(result)

    @contextmanager
    def preload(self):
        # Use the real single worker and model-load endpoint with no runner.
        entered, proceed = threading.Event(), threading.Event()

        def renew(*args, **kwargs):
            entered.set()
            return proceed.wait(8)

        with (
            patch.object(self.app.warm, "renew", side_effect=renew),
            patch(
                "jarvis.web.new_qwen_turn", side_effect=AssertionError("unexpected model startup")
            ) as launch,
        ):
            try:
                self.api("model-load", self.model, 202)
                self.assertTrue(entered.wait(2))
                yield
            finally:
                proceed.set()
                self.app.executor.submit(lambda: None).result(3)
                launch.assert_not_called()

    def test_recover_one_current_render_without_saved_prompt_or_gallery(self):
        self.assertEqual(self.post("render-current", {}), {"id": None})
        first = self.post("render", IDEA, 202)
        self.wait(first, "running")
        self.assertEqual(self.post("render-current", {}), first)
        self.post("render-current", {"id": "other"}, 400)
        self.post("render-cancel", first)
        self.wait(first, "cancelled")
        self.assertEqual(self.post("render-current", {}), first)

    def test_editor_owner_only_one_dedicated_grant(self):
        for action in ("editor", "render-current"):
            self.post(action, {}, 403, {"Authorization": "Bearer " + self.app.agent_token})
            with patch.object(self.app.agent.tools, "policy", "read-only"):
                self.post(action, {}, 403)
            self.post(action, {"path": "/tmp/example.mp4"}, 400)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.post("editor", {}), {"grant": "b" * 64})
        self.assertEqual(self.calls, [("session", None, {}), ("panel", "a" * 64, {})])
        self.session["token"] = "bad"
        self.post("editor", {}, 400)

    def test_image_waits_for_preload_and_reserves_the_next_turn(self):
        self.state = dict(status="done", progress=1, images=[IMAGE, SECOND])
        with self.preload():
            ticket = self.post("render", IDEA, 202)
            result = self.post("render-status", ticket)
            self.assertEqual(result["status"], "queued")
            self.assertIn("finish loading", result["message"])
            self.assertTrue(self.app.active)
            self.assertFalse(self.app.load_cancel.is_set())
            self.post("render", IDEA, 400)
            self.api("model-unload", self.model, 400)
            self.api("chat", dict(prompt="another turn"), 400)
            self.drop.assert_not_called()
            self.prepare.assert_not_called()
            self.transport.assert_not_called()
        self.assertEqual(self.wait(ticket, "done")["completed"], 2)
        self.assertIsNone(self.app.active)
        self.assertIsNone(self.app.loading)
        self.prepare.assert_called_once()
        self.drop.assert_called_once()
        self.assertEqual([op for op, _, _ in self.calls], ["session", "run", "status", "release"])

    def test_queued_image_cancel_discards_prompt_without_cancelling_load(self):
        self.state = dict(status="done", progress=1, images=[IMAGE, SECOND])
        with self.preload():
            ticket = self.post("render", IDEA, 202)
            result = self.post("render-cancel", ticket)
            self.assertEqual(result["status"], "cancelled")
            self.assertIsNone(self.app.active)
            self.assertIsNone(self.app.prompt_studio.renderer._pending)
            self.assertTrue(self.app.loading)
            self.assertFalse(self.app.load_cancel.is_set())
            replacement = self.post("render", dict(IDEA, prompt="Another kite"), 202)
            self.post("render-cancel", ticket, 400)
        self.wait(replacement, "done")
        self.assertEqual(
            [body["prompt"] for op, _, body in self.calls if op == "run"], ["Another kite"]
        )
        self.drop.assert_called_once()
        self.assertIsNone(self.app.active)

    def test_queue_rechecks_read_only_and_does_not_claim_failed_submissions(self):
        held = []

        def reject(fn, *args):
            held.append((fn, args))
            raise RuntimeError

        with patch.object(self.app.executor, "submit", side_effect=reject):
            self.post("render", IDEA, 400)
        self.assertFalse(self.app.active)
        self.assertIsNone(self.app.prompt_studio.renderer._pending)
        fn, args = held.pop()
        self.assertEqual(len(args), 1)
        self.assertNotIn(IDEA["prompt"], args)
        fn(*args)
        with self.preload():
            ticket = self.post("render", IDEA, 202)
            self.enterContext(patch.object(self.app.agent.tools, "policy", "read-only"))
        self.assertIn("read-only", self.wait(ticket, "error")["message"])
        self.transport.assert_not_called()
        self.prepare.assert_not_called()
        self.assertFalse(self.app.active)

    def test_render_pages_and_new_job_revokes_previous_outputs(self):
        ticket = self.post("render", IDEA, 202)
        self.assertEqual(set(ticket), {"id"})
        result = self.wait(ticket, "running")
        self.assertTrue(self.app.active)
        self.assertEqual(result["progress"], 0.2)
        self.drop.assert_called_once()
        self.release.assert_called_once_with(self.app.agent.settings.database)
        self.assertEqual(
            self.calls[:2],
            [
                ("session", None, {}),
                ("run", self.session["token"], dict(IDEA, ticket=ticket["id"])),
            ],
        )
        self.post("render", IDEA, 400)
        self.post("render-cancel", {"id": "old"}, 400)
        self.post("render-image", dict(ticket, index=0), 400)
        self.state = dict(status="done", progress=1, images=[IMAGE, SECOND])
        result = self.wait(ticket, "done")
        self.assertEqual(result["completed"], 2)
        self.assertIsNone(self.app.active)
        self.assertEqual(
            self.calls[-1], ("release", self.session["token"], dict(ticket=ticket["id"]))
        )
        for secret in [self.session["token"], IMAGE, IDEA["prompt"]]:
            self.assertNotIn(secret, json.dumps(result))
        for invalid in [True, 2, -1, "0"]:
            self.post("render-image", dict(ticket, index=invalid), 400)
        self.connection.assert_not_called()
        conn = self.connection.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.headers.get_content_type.return_value = "image/png"
        prefix = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        response.read.return_value = prefix + struct.pack(">II", 768, 768)
        code, raw, headers = self.request(BASE + "render-image", dict(ticket, index=1))
        self.assertEqual(code, 200)
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertIn("no-store", headers["Cache-Control"])
        self.assertEqual(raw, response.read.return_value)
        conn.request.assert_called_once_with(
            "GET", "/file/" + SECOND, headers={"Accept-Encoding": "identity"}
        )
        response.read.return_value = prefix + struct.pack(">II", 768, 9000)
        self.post("render-image", dict(ticket, index=1), 400)
        other = self.post("render", IDEA, 202)
        self.wait(other, "done")
        self.post("render-image", dict(ticket, index=1), 400)
        self.post("render-status", ticket, 400)

    def test_cancel_stays_bound_and_releases_model(self):
        ticket = self.post("render", IDEA, 202)
        self.wait(ticket, "running")
        self.state = dict(status="running", progress=0.5, images=[IMAGE])
        for _ in range(80):
            if self.post("render-status", ticket)["completed"] == 1:
                break
            time.sleep(0.01)
        self.post("render-cancel", ticket)
        self.assertEqual(self.wait(ticket, "cancelled")["completed"], 1)
        self.assertIsNone(self.app.active)
        self.assertEqual(
            [op for op, _, _ in self.calls if op != "status"],
            ["session", "run", "cancel", "release"],
        )

    def test_fail_closed_before_any_render(self):
        for bad in (
            dict(count=9),
            dict(count=True),
            dict(model="wan22"),
            dict(model=[]),
            dict(path="other"),
            dict(prompt=self.app.token),
            dict(width=77),
            dict(negative=" " * 2100),
            dict(prompt=" "),
        ):
            self.post("render", dict(IDEA, **bad), 400)
        for path, body in (
            ("render", IDEA),
            ("render-status", dict(id="test")),
            ("render-image", dict(id="test", index=0)),
            ("render-cancel", dict(id="test")),
        ):
            self.post(path, body, 403, {"Authorization": "Bearer " + self.app.agent_token})
        with patch.object(self.app.agent.tools, "policy", "read-only"):
            self.post("render", IDEA, 403)
        self.prepare.assert_not_called()
        self.session["busy"] = True
        self.wait(self.post("render", IDEA, 202), "error")
        self.drop.assert_not_called()
        self.release.assert_not_called()
        self.assertFalse(self.app.active)
        self.assertEqual(self.calls, [("session", None, {})])

    def test_unexpected_status_cannot_turn_into_file_proxy(self):
        for row in (
            dict(status="done", images=[IMAGE]),
            dict(status="done", images=[IMAGE, IMAGE]),
            dict(status="running", images=["../old.png"]),
            dict(status="running", images=[], progress=float("nan")),
        ):
            with self.assertRaises(ValueError):
                frame_render._check(row, 2)
        self.state = dict(status="done", progress=1, images=[IMAGE, "private.png"])
        ticket = self.post("render", IDEA, 202)
        result = self.wait(ticket, "error")
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(result["completed"], 0)
        self.post("render-image", dict(ticket, index=0), 400)
        self.connection.assert_not_called()
        self.assertFalse(self.app.active)

        self.assertEqual([op for op, _, _ in self.calls][-3:], ["cancel", "status", "release"])

    def test_lost_submit_receipt_never_replays_job(self):
        def lose_receipt(action, token=None, **body):
            result = self.call(action, token, **body)
            if action == "run":
                raise TimeoutError("hidden network details")
            return result

        self.transport.side_effect = lose_receipt
        ticket = self.post("render", IDEA, 202)
        result = self.wait(ticket, "error")
        self.assertNotIn("hidden network details", json.dumps(result))
        self.assertEqual(
            [op for op, _, _ in self.calls], ["session", "run", "cancel", "status", "release"]
        )
        self.assertTrue(all(body.get("ticket") == ticket["id"] for _, _, body in self.calls[1:]))


class StudioTransportTests(unittest.TestCase):
    def test_session_and_submission_are_local_and_bounded(self):
        with patch.object(frame_render.http.client, "HTTPConnection") as http:
            conn = http.return_value
            response = conn.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.headers.get_content_type.return_value = "application/json"
            response.getheader.return_value = "identity"
            response.read.return_value = b'{"version":1}'
            self.assertEqual(frame_render._call("session"), {"version": 1})
            http.assert_called_once_with("127.0.0.1", 8177, timeout=5)
            method, path, raw, headers = conn.request.call_args.args
            self.assertEqual((method, path, raw), ("GET", "/api/jarvis-session", None))
            self.assertNotIn("X-Studio-Token", headers)
            response.read.return_value = b'{"started":true}'
            self.assertTrue(frame_render._call("run", "secret", ticket="test", **IDEA)["started"])
            method, path, raw, headers = conn.request.call_args.args
            self.assertEqual((method, path), ("POST", "/api/jarvis-run"))
            self.assertEqual(headers["X-Studio-Token"], "secret")
            self.assertEqual(json.loads(raw), dict(IDEA, ticket="test"))
            for status, encoding, data in [
                (302, "identity", b"{}"),
                (200, "gzip", b"{}"),
                (200, "identity", b"{}" + b" " * 8191),
                (200, "identity", b"[]"),
            ]:
                response.status = status
                response.getheader.return_value = encoding
                response.read.return_value = data
                with self.assertRaises(ValueError):
                    frame_render._call("session")
            response.read.assert_called_with(8193)
