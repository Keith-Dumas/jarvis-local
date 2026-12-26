"""Exercise the one-shot SSH command with local pipes and a disposable model socket."""

import fcntl
import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1] / "deploy/agents/worker.py"
ASK = dict(type="ask", prompt="Only synthetic input", limit=612)


class WorkerDisconnectTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        self.root = self.home / ".local/share/jarvis-agent"
        (self.root / "run").mkdir(parents=True)
        (self.root / "profile").write_text(f"nine {int(time.time()) + 300}")
        self.listener = self.enterContext(socket.socket(socket.AF_UNIX))
        self.listener.bind(str(self.root / "run/model.sock"))
        self.listener.listen()
        self.listener.settimeout(3)

    def launch(self, channel=subprocess.PIPE):
        proc = self.enterContext(
            subprocess.Popen(
                [sys.executable, "-I", "-B", str(BRIDGE), "request"],
                env={"HOME": str(self.home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                stdin=channel,
                stdout=channel,
                stderr=subprocess.PIPE,
            )
        )
        self.addCleanup(proc.kill)
        return proc

    def submit(self, request=ASK):
        proc = self.launch()
        proc.stdin.write(json.dumps(request).encode())
        proc.stdin.close()  # Normal SSH completion of the request, not a cancellation.
        return proc

    def accept(self, endpoint="/v1/chat/completions", *, guest=False):
        model = self.enterContext(self.listener.accept()[0])
        model.settimeout(2)
        with model.makefile("rb") as stream:
            self.assertEqual(stream.readline(), f"POST {endpoint} HTTP/1.1\r\n".encode())
            size = None
            while line := stream.readline().strip():
                if line.lower().startswith(b"content-length:"):
                    size = int(line.split(b":")[1])
            self.assertIsNotNone(size)
            payload = json.loads(stream.read(size))
            self.assertEqual(payload["messages"][-1]["content"], ASK["prompt"])
            self.assertIs(payload["stream"], guest)
        return model

    def assert_lock(self, *, held):
        with (self.root / "run/agent.lock").open("r+b") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.assertTrue(held)
            else:
                self.assertFalse(held)

    def finish(self, proc, model):
        body = json.dumps(
            dict(choices=[dict(finish_reason="stop", message=dict(content="Ready"))])
        ).encode()
        model.sendall(f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
        self.assertEqual(proc.wait(timeout=2), 0)
        self.assertEqual(proc.stderr.read(), b"")
        self.assert_lock(held=False)

    def assert_abandoned(self, proc, model):
        self.assertEqual(proc.wait(timeout=2), 1)
        try:
            self.assertEqual(model.recv(1), b"")
        except ConnectionResetError:
            # If cancellation beats the worker reading a partial HTTP body,
            # Linux reports a reset for the unread bytes. Both paths disconnect.
            pass
        self.assertEqual(proc.stderr.read(), b"")
        self.assert_lock(held=False)

    def test_disconnect_during_headers_body_and_context_count_releases_slot_for_retry(self):
        for stage in ("headers", "body", "template"):
            with self.subTest(stage=stage):
                if stage == "template":
                    proc = self.submit(dict(ASK, limit=8192))
                    model = self.accept("/v1/chat/completions/input_tokens")
                else:
                    proc = self.submit()
                    model = self.accept()
                if stage == "body":
                    model.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 120\r\n\r\n{")
                self.assert_lock(held=True)
                proc.stdout.close()
                self.assert_abandoned(proc, model)
                retry = self.submit()
                self.finish(retry, self.accept())
                self.assertEqual(json.loads(retry.stdout.read())["answer"], "Ready")

    def test_socketpair_request_half_close_is_normal_but_full_close_cancels(self):
        for abandon in (False, True):
            client, bridge = socket.socketpair()
            with self.subTest(abandon=abandon), client, bridge:
                proc = self.launch(bridge)
                client.sendall(json.dumps(ASK).encode())
                client.shutdown(socket.SHUT_WR)
                model = self.accept()
                self.assert_lock(held=True)
                if abandon:
                    client.close()
                    self.assert_abandoned(proc, model)
                else:
                    self.finish(proc, model)
                    self.assertEqual(json.loads(client.recv(4096))["answer"], "Ready")

    def guest_stream(self, duration=1500):
        proc = self.submit(dict(ASK, guest_ms=duration))
        model = self.accept(guest=True)
        model.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
            b'data: {"choices":[{"delta":{"reasoning_content":"private"}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"First fact."}}]}\n\n'
        )
        return proc, model

    def test_guest_expiry_unblocks_stalled_socket_and_only_preserves_visible_text(self):
        proc, model = self.guest_stream(350)
        self.assertEqual(proc.wait(timeout=2), 0)
        self.assertEqual(
            json.loads(proc.stdout.read()),
            dict(error="time_limit", draft="First fact.", token_limit=612, prompt_tokens=None),
        )
        self.assertEqual(model.recv(1), b"")
        self.assertEqual(proc.stderr.read(), b"")
        self.assert_lock(held=False)

    def test_guest_disconnect_in_either_direction_must_not_look_like_expiry(self):
        proc, model = self.guest_stream()
        proc.stdout.close()
        self.assert_abandoned(proc, model)
        proc, model = self.guest_stream()
        model.close()
        self.assertEqual(proc.wait(timeout=2), 0)
        self.assertEqual(
            json.loads(proc.stdout.read()), dict(error="Worker unavailable or response incomplete")
        )
        self.assert_lock(held=False)

    def test_guest_stop_and_token_limit_preserve_their_distinct_results(self):
        for finish in ("stop", "length"):
            proc, model = self.guest_stream()
            event = dict(
                choices=[dict(delta=dict(content=" Last."), finish_reason=finish)],
                timings=dict(predicted_n=612),
            )
            model.sendall(b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n")
            self.assertEqual(proc.wait(timeout=2), 0)
            result = json.loads(proc.stdout.read())
            self.assertEqual(result["tokens"], 612)
            self.assertEqual(result["answer" if finish == "stop" else "draft"], "First fact. Last.")
            self.assertEqual(result.get("error"), None if finish == "stop" else "response_limit")
            self.assert_lock(held=False)

    def test_reply_pipe_already_closed_never_reaches_model(self):
        proc = self.launch()
        proc.stdout.close()
        proc.stdin.write(json.dumps(ASK).encode())
        proc.stdin.close()
        self.assertEqual(proc.wait(timeout=2), 1)
        self.assertEqual(proc.stderr.read(), b"")
        self.assertFalse((self.root / "run/agent.lock").exists())
        self.listener.setblocking(False)
        with self.assertRaises(BlockingIOError):
            self.listener.accept()
