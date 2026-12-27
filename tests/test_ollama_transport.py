"""Synthetic HTTP/1.1 Ollama traffic. No model, proxy or real user archive is needed."""

import fcntl
import json
import os
import resource
import socket
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from jarvis import ollama
from jarvis.ollama import OllamaClient, OllamaError, cpu_embeddings
from jarvis.streaming import Cancelled, StreamError


class _Server(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def handle(self):
        # The client closes immediately on a malformed or oversized record.
        with suppress(ConnectionResetError, BrokenPipeError):
            super().handle()

    def do_GET(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        payload = json.loads(raw) if raw else {}
        self.server.requests.append((self.client_address, self.path, raw))
        status, body = self.server.reply(self.path, payload)
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/redirect")
        if isinstance(body, list):
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for block in body:
                self.wfile.write(b"%x\r\n" % len(block) + block + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
        else:
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    do_POST = do_GET


def _reply(path, data):
    if path.endswith("/embed"):
        return 200, {"embeddings": [[float(ord(item[0]))] for item in data["input"]]}
    if path.endswith("/generate"):
        return 200, {"done": True, "done_reason": "unload"}
    if path.endswith("/chat"):
        return 200, [b'{"message":{"content":"\xf0', b'\x9f\x98\x80"}}\r\n{"done":true}']
    return 200, {"models": [{"name": "toy:1b"}]}


class OllamaTransportTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
        self.server.requests = []
        self.server.reply = _reply
        worker = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.client = OllamaClient(f"http://127.0.0.1:{self.server.server_port}/scope", timeout=2)
        self.addCleanup(self.client.close)

    def test_reasoning_uses_only_supported_ollama_controls(self):
        with patch.object(ollama.reasoning, "get_effort", return_value="high"):
            for tag, expected in (
                ("qwen3.5:4b-q4_K_M", True),
                ("Qwen3.5:2B", True),
                ("qwen3:30b", True),
                ("gpt-oss:20b", "high"),
                ("qwen3-coder:30b", None),
                ("unknown", None),
            ):
                self.client.chat(tag, [])
                request = json.loads(self.server.requests[-1][2])
                self.assertEqual(request.get("think"), expected, tag)
        self.assertEqual(len(self.server.requests), 6)

    def test_reuse_fresh_metadata_but_isolate_generation_and_unload(self):
        with patch.dict(os.environ, http_proxy="http://127.0.0.1:1", no_proxy=""):
            self.assertEqual(self.client.running_models(timeout=0.5), [{"name": "toy:1b"}])
            self.assertEqual(self.client.embed("toy", ["X"]), [[88]])
            self.client.unload("toy:1b")
            self.client.running_models()
            self.assertEqual(self.client.chat("toy", [])["content"], "😀")
        self.assertEqual(
            [r[1] for r in self.server.requests],
            [f"/scope/api/{name}" for name in ("ps", "embed", "ps", "generate", "ps", "chat")],
        )
        peers = [r[0] for r in self.server.requests]
        self.assertEqual(len({peers[i] for i in (0, 1, 2, 4)}), 1)
        self.assertNotIn(peers[0], [peers[3], peers[5]])
        self.assertEqual(self.client.timeout, 2)

    def test_close_peer_shutdown_expiry_and_endpoint_change_drop_idle_socket(self):
        self.client.running_models()
        self.client.close()
        self.client.running_models()
        self.client._idle.idle[-1].sock.shutdown(socket.SHUT_RDWR)
        self.client.running_models()
        with patch.object(ollama, "time") as clock:
            clock.monotonic.return_value = float("inf")
            self.client.running_models()
        self.client.base_url += "/another"
        self.client.running_models()
        self.assertEqual(len({r[0] for r in self.server.requests}), 5)

    def test_reuse_idle_socket_above_select_descriptor_limit(self):
        if 0 < resource.getrlimit(resource.RLIMIT_NOFILE)[0] <= 1024:
            self.skipTest("Requires file descriptors above 1023")
        self.client.running_models()
        connection = self.client._idle.idle[-1]
        with connection.sock as original:
            fd = fcntl.fcntl(original, fcntl.F_DUPFD_CLOEXEC, 1024)
            connection.sock = socket.socket(fileno=fd)
        self.client.running_models()
        self.assertEqual(len({r[0] for r in self.server.requests}), 1)

    def test_parallel_batches_are_independent(self):
        self.client.running_models()
        words = list("abcdefghijklmno")
        with ThreadPoolExecutor(4) as workers:
            results = list(workers.map(lambda word: self.client.embed("toy", [word]), words))
        self.assertEqual(results, [[[ord(word)]] for word in words])

    def test_exact_duplicates_preserve_order_and_independent_vectors_only_within_batch(self):
        texts = ["é", "A", "e\u0301", "A", "é"]
        with cpu_embeddings(True):
            result = self.client.embed("toy", texts)
        self.assertEqual(result, [[233], [65], [101], [65], [233]])
        result[0][0] = 1
        self.assertEqual(result[-1], [233])
        self.client.embed("toy", texts)
        bodies = [json.loads(r[2]) for r in self.server.requests]
        self.assertEqual(bodies[0]["input"], ["é", "A", "e\u0301"])
        self.assertEqual(bodies[0]["options"], {"num_gpu": 0})
        self.assertEqual(bodies[0]["keep_alive"], 0)
        self.assertEqual(bodies[0]["input"], bodies[1]["input"])
        self.assertNotIn("options", bodies[1])

    def test_validate_vectors_before_expansion(self):
        for invalid in (
            [],
            [[], [1]],
            [[1], [2, 3]],
            [[1], [True]],
            [[1], [float("nan")]],
            [[1], [10**400]],
            [[1], [2], [3]],
            [[1] * 16385] * 2,
        ):
            with (
                patch.object(self.client, "_request", return_value={"embeddings": invalid}),
                self.assertRaises(OllamaError),
            ):
                self.client.embed("toy", ["a", "b", "a"])

    def test_chat_handles_split_unicode_multiple_records_and_no_terminal_newline(self):
        messages = [{"role": "user", "content": "Tell me about ⭐✨"}]
        self.client.keep_alive = "30s"
        result = self.client.chat("toy", messages)
        self.assertEqual(result["content"], "😀")
        raw = self.server.requests[0][2]
        self.assertIn("⭐✨".encode(), raw)
        self.assertEqual(json.loads(raw)["messages"], messages)
        self.assertEqual(json.loads(raw)["keep_alive"], "30s")
        self.assertLess(len(raw), len(json.dumps(json.loads(raw))))

    def test_provider_failures_are_bounded_without_replay_or_redirects(self):
        with patch.object(ollama, "_MAX_RESPONSE", 30):
            for status, body in (
                (302, {}),
                (500, {}),
                (200, b"{" * 31),
                (200, [b" " * 30, b"{}"]),
                (200, b"\xff"),
                (200, b"[]"),
            ):
                self.server.reply = lambda path, data: (status, body)
                with self.assertRaises(OllamaError):
                    self.client.embed("toy", ["text"])
        self.assertEqual([r[1] for r in self.server.requests], ["/scope/api/embed"] * 6)

    def test_stream_guard_across_chunks_and_cancel_before_start(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(Cancelled):
            list(self.client.chat_stream("toy", [], cancel=cancel))
        self.assertFalse(self.server.requests)
        with patch.object(ollama, "_MAX_RECORD", 30):
            for chunks in ([b" " * 24, b" " * 7], [b" " * 24, b" " * 6 + b"\n"], [b"\xff\n"]):
                self.server.reply = lambda path, data: (200, chunks)
                with self.assertRaises(StreamError):
                    self.client.chat("toy", [])

    def test_reject_invalid_provider_urls_before_any_transfer(self):
        for url in (
            "http://@localhost",
            "http://" + "u:p@localhost",
            "http://localhost:99999",
            "file:/",
        ):
            client = OllamaClient(url)
            with self.assertRaises(OllamaError):
                client.embed("toy", ["local"])
            with self.assertRaises(OllamaError):
                client.chat("toy", [])

    def test_metadata_observers_reuse_the_socket_but_report_new_chunked_results(self):
        self.client.running_models()
        self.server.reply = lambda path, data: (200, [b'{"models":[', b'{"name":"changed"}', b"]}"])
        with patch.object(ollama.qwen4, "installed_models", return_value=[]):
            self.assertEqual(self.client.observer().models(), ["changed"])
            self.assertEqual(self.client.observer().models(), ["changed"])
        self.assertEqual(self.client.timeout, 2)
        self.assertEqual(len(set(row[0] for row in self.server.requests)), 1)
