"""Exercise the metadata inspector against a disposable loopback HTTP service."""

import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import ollama_capacity as capacity

MODEL = "catalog/test-model:9b-q8_0"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        test = self.server.test
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        test.calls.append((self.command, self.path, body))
        if self.path == test.delay:
            time.sleep(0.5)
            return
        value = test.data.get(self.path, {})
        raw = value if isinstance(value, bytes) else json.dumps(value).encode()
        if self.path == test.redirect:
            self.send_response(307)
            self.send_header("Location", test.agent.settings.ollama_url + "/unexpected")
        else:
            self.send_response(200)
        if test.length:
            self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_POST = do_GET


class CapacityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server = server
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(thread.join, 1)
        cls.addClassCleanup(server.shutdown)

    def setUp(self):
        self.server.test = self
        self.delay = self.redirect = ""
        self.length = True
        self.calls = []
        self.agent = SimpleNamespace(
            settings=SimpleNamespace(ollama_url=f"http://localhost:{self.server.server_port}")
        )
        self.tag = {"name": MODEL, "size": 1024, "details": {"quantization_level": "Q8_0"}}
        self.info = {
            "general.architecture": "qwen35",
            "qwen35.context_length": 262144,
            "qwen35.block_count": 4,
            "qwen35.attention.head_count": 16,
            "qwen35.attention.head_count_kv": None,
            "qwen35.embedding_length": 4096,
            "qwen35.attention.key_length": 256,
            "qwen35.attention.value_length": 256,
            "qwen35.full_attention_interval": 2,
            "qwen35.vision.block_count": 99,
        }
        self.show = {
            "capabilities": ["completion", "vision"],
            "model_info": self.info,
            "parameters": "private-fixture",
            "template": "private-fixture",
            "tensors": [
                dict(name=f"blk.{i}.attn_{role}.weight", shape=[4096, 1024])
                for i in (1, 3)
                for role in "kv"
            ],
        }
        self.data = {
            "/api/tags": {"models": [self.tag, {"name": "other", "size": 100}]},
            "/api/show": self.show,
            "/api/ps": {"models": [{"name": "other", "context_length": 2048}]},
        }

    def inspect(self):
        return capacity.inspect_model(self.agent, MODEL)

    def test_minimal_requests_no_proxy_no_prompt_and_exact_output(self):
        with patch.dict(os.environ, HTTP_PROXY="http://127.0.0.1:1", NO_PROXY=""):
            result = self.inspect()
        self.assertEqual(
            result,
            dict(
                name=MODEL,
                size_bytes=1024,
                context_length=262144,
                architecture="qwen35",
                block_count=4,
                head_count=16,
                kv_heads=4,
                embedding_length=4096,
                key_length=256,
                value_length=256,
                loaded_context=None,
                quantization="Q8_0",
                embedding_only=False,
                full_attention_interval=2,
            ),
        )
        self.assertEqual(
            self.calls,
            [
                ("GET", "/api/tags", b""),
                ("POST", "/api/show", json.dumps({"model": MODEL}).encode()),
                ("GET", "/api/ps", b""),
            ],
        )

    def test_embedding_and_loaded_window(self):
        self.data["/api/ps"]["models"].append(dict(name=MODEL, context_length=8192))
        self.show.update(
            model_info={"general.architecture": "bert"},
            capabilities=["embedding"],
            details={"quantization_level": "F16"},
        )
        result = self.inspect()
        self.assertTrue(result["embedding_only"])
        self.assertEqual(result["loaded_context"], 8192)
        self.assertIsNone(result["context_length"])
        self.assertIsNone(result["kv_heads"])
        self.assertEqual(result["quantization"], "F16")

    def test_incomplete_or_mismatched_tensors_are_not_extrapolated(self):
        self.show["tensors"][-1]["shape"][1] = 512
        self.assertIsNone(self.inspect()["kv_heads"])
        self.show["tensors"].pop()
        self.assertIsNone(self.inspect()["kv_heads"])
        for value in (4, [0, 4, 0, 4]):
            self.info["qwen35.attention.head_count_kv"] = value
            self.assertEqual(self.inspect()["kv_heads"], 4)

    def test_no_aliases_or_freeform_names(self):
        for model in (
            None,
            {},
            1,
            "",
            "a" * 201,
            "foo/bar/../../a",
            "other\n",
            "file:///tmp/note",
            "example:cloud",
            "example:q4-cloud",
            "jarvis-qwen4:latest",
        ):
            with self.subTest(model=model), self.assertRaises(ValueError):
                capacity.inspect_model(self.agent, model)
        self.assertFalse(self.calls)
        with self.assertRaises(ValueError):
            capacity.inspect_model(self.agent, MODEL.upper())
        self.assertEqual(self.calls, [("GET", "/api/tags", b"")])

    def test_only_literal_loopback_hosts(self):
        for url in [
            "http://localhost:65536",
            "http://localhost:0",
            "http://user@localhost",
            "http://localhost.example.org",
            "http://127.0.0.1/path",
            "http://127.0.0.1?",
            "http://0.0.0.0",
            "http://[::1]#x",
            "https://[::2]",
            "http://127.1",
            "file:///x",
        ]:
            self.agent.settings.ollama_url = url
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.inspect()
        self.assertFalse(self.calls)
        self.assertEqual(capacity._endpoint("https://[::1]:11434/")[1:], ("::1", 11434))
        self.assertEqual(capacity._endpoint("http://localhost:11434")[1:], ("127.0.0.1", 11434))

    def test_remote_or_ambiguous_tags_never_trigger_show(self):
        for key, bad in (
            ("remote_model", "cloud"),
            ("remote_host", "example.org"),
            ("size", True),
            ("model", "other"),
            ("size", 0),
        ):
            with patch.dict(self.tag, {key: bad}), self.assertRaises(ValueError):
                self.inspect()
        self.data["/api/tags"]["models"].append(self.tag)
        with self.assertRaises(ValueError):
            self.inspect()
        self.assertEqual({r[1] for r in self.calls}, {"/api/tags"})

    def test_ignores_redirects_and_limits_payload_even_without_content_length(self):
        self.redirect = "/api/show"
        with self.assertRaises(ValueError):
            self.inspect()
        self.assertEqual([r[1] for r in self.calls], ["/api/tags", "/api/show"])
        self.redirect = ""
        self.data["/api/tags"]["extra"] = "x" * 4096
        for self.length in (True, False):
            with patch.object(capacity, "_LIMIT", 1024), self.assertRaises(ValueError):
                self.inspect()

    def test_timeout_and_private_errors(self):
        self.delay = "/api/show"
        with patch.object(capacity, "_TIMEOUT", 0.1), self.assertRaises(ValueError):
            self.inspect()
        self.delay = ""
        for bad in (
            b'{"private-fixture":',
            b"\xff",
            {"error": "private-fixture"},
            [],
            {},
            {"model_info": {"general.architecture": "<private-fixture>"}},
        ):
            self.data["/api/show"] = bad
            with self.assertRaises(ValueError) as err:
                self.inspect()
            self.assertNotIn("private-fixture", str(err.exception))

    def test_invalid_numbers_fail_closed(self):
        for value in (True, "256", 0, -8, 0.5, 2**63):
            with (
                patch.dict(self.info, {"qwen35.context_length": value}),
                self.assertRaises(ValueError),
            ):
                self.inspect()
        self.data["/api/ps"]["models"].append(dict(name=MODEL, context_length=False))
        with self.assertRaises(ValueError):
            self.inspect()
