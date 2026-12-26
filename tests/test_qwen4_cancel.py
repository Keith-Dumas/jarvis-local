"""The native runner must honor stop and timeout at each blocking boundary."""

import io
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import qwen4

COUNT = "/v1/chat/completions/input_tokens"
CHAT = "/v1/chat/completions"
REPLY = (
    b'data: {"choices":[{"delta":{"content":"Part"}}],"timings":{"predicted_n":5}}\n'
    b'data: {"choices":[{"delta":{"content":" end"},"finish_reason":"stop"}],'
    b'"timings":{"predicted_n":7,"predicted_ms":200}}\n'
    b"data: [DONE]\n"
)


class NativeCancelTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.enterContext(patch.object(qwen4, "time", SimpleNamespace(monotonic=lambda: self.now)))
        self.turn = self.enterContext(
            qwen4.ModelTurn(threading.Event(), context=131072, response_tokens=4096, timeout=10)
        )
        self.turn.address = "simulated"
        self.turn.window = 16384
        self.turn.process = None
        self.runner = self.enterContext(
            patch.object(self.turn, "_runner", side_effect=AssertionError)
        )
        self.requests = []
        self.timeouts = []
        self.status = 200
        self.on_count = None
        self.on_read = None
        self.reads = 0
        self.wire = REPLY
        self.enterContext(patch.object(qwen4, "UnixHTTP", self.client))

    def client(self, address, timeout):
        self.timeouts.append(timeout)
        return self

    def request(self, method, route, payload, headers):
        self.requests.append(route)

    def getresponse(self):
        route = self.requests[-1]
        if route == CHAT:
            self.data = io.BytesIO(self.wire)
            return self
        if route == COUNT and self.on_count:
            self.on_count()
        data = {
            COUNT: b'{"object":"response.input_tokens","input_tokens":1234}',
            "/apply-template": b'{"prompt":"synthetic"}',
            "/tokenize": b'{"tokens":[1,2,3]}',
        }
        response = io.BytesIO(data[route])
        response.status = self.status if route == COUNT else 200
        return response

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def readline(self, limit):
        self.reads += 1
        if self.on_read:
            self.on_read()
        return self.data.readline(limit)

    def stream(self, large=False):
        text = "x" * 25000 if large else "synthetic"
        return self.turn.chat_stream([{"role": "user", "content": text}])

    def test_cancel_during_reading_progress_does_not_send_prompt(self):
        self.turn.progress = lambda *_: self.turn.cancel.set()
        with self.assertRaises(qwen4.Cancelled):
            list(self.stream())
        self.assertFalse(self.requests)
        self.assertIsNone(self.turn.deadline)

    def test_cancel_during_loading_progress_does_not_start_runner(self):
        self.turn.address = None
        self.turn.progress = lambda *_: self.turn.cancel.set()
        with self.assertRaises(qwen4.Cancelled):
            list(self.stream())
        self.runner.assert_not_called()
        self.assertFalse(self.requests)

    def test_cancel_during_count_skips_fallback_and_inference(self):
        for self.status in (200, 404):
            with self.subTest(status=self.status):
                self.turn.cancel.clear()
                self.requests.clear()
                self.on_count = self.turn.cancel.set
                with self.assertRaises(qwen4.Cancelled):
                    list(self.stream(large=True))
                self.assertEqual(self.requests, [COUNT])
                self.assertIsNone(self.turn.deadline)

    def expire(self):
        self.now += 10

    def test_preflight_and_generation_share_one_timeout(self):
        self.on_count = self.expire
        with self.assertRaisesRegex(qwen4.ResponseTimeout, "timed out"):
            list(self.stream(large=True))
        self.assertEqual(self.requests, [COUNT])
        self.assertLessEqual(self.timeouts[0], 10)
        self.assertIsNone(self.turn.deadline)

    def test_cancel_after_delta_prevents_another_blocking_read(self):
        server = self.stream()
        self.assertEqual(next(server)["message"]["content"], "Part")
        self.turn.cancel.set()
        with self.assertRaises(qwen4.Cancelled):
            next(server)
        self.assertEqual(self.reads, 1)
        self.assertIsNone(self.turn.deadline)

    def test_generation_timeout_is_distinct_from_cancellation_and_transport_errors(self):
        stream = self.stream()
        self.assertEqual(next(stream)["message"]["content"], "Part")
        self.expire()
        with self.assertRaises(qwen4.ResponseTimeout):
            next(stream)
        self.assertEqual(self.reads, 1)
        self.assertIsNone(self.turn.deadline)

    def test_large_reply_extends_only_the_default_chat_deadline(self):
        self.turn.window = 131072
        self.turn.response_tokens = 65536
        for timeout, agent in ((300, False), (10, False), (300, True)):
            with self.subTest(timeout=timeout, agent=agent):
                self.turn.timeout = timeout
                self.turn.fit_reply = agent
                self.assertTrue(list(self.stream())[-1]["done"])
                if timeout == 300 and not agent:
                    self.assertGreater(self.timeouts[-1], 65536 / 6)
                    self.assertLessEqual(self.timeouts[-1], 43200)
                else:
                    self.assertEqual(self.timeouts[-1], timeout)
                self.assertIsNone(self.turn.deadline)

    def test_fitted_chat_never_exposes_truncated_tool_arguments(self):
        self.turn.response_tokens = 65536
        self.turn._launch_capacity = self.turn.window
        self.wire = (
            b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,'
            b'"function":{"name":"write_file","arguments":"{"}}]}}]}\n'
            b'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n'
            b"data: [DONE]\n"
        )
        with self.assertRaisesRegex(qwen4.StreamError, "response limit") as caught:
            next(
                self.turn.chat_stream(
                    [{"role": "user", "content": "Save a fixture"}],
                    [{"type": "function", "function": {"name": "write_file", "parameters": {}}}],
                )
            )
        self.assertNotIsInstance(caught.exception, qwen4.ResponseLimit)
        self.assertEqual(self.turn.last_reply_limit, 16384 - 1234)
        self.assertEqual(self.requests, [COUNT, CHAT])

    def test_prompt_alone_filling_the_context_has_no_visible_text(self):
        with self.assertRaisesRegex(qwen4.ContextLimit, "no room"):
            self.turn._fit_agent_payload({}, 4096, 4096)
        self.assertFalse(self.requests)

    def test_keepalive_cannot_delay_cancellation(self):
        self.wire = b": status\n\n" + REPLY
        self.on_read = self.turn.cancel.set
        with self.assertRaises(qwen4.Cancelled):
            list(self.stream())
        self.assertEqual(self.reads, 1)

    def test_late_or_pressure_stopped_text_cannot_become_a_success(self):
        for self.on_read, error in (
            (self.expire, "timed out"),
            (self.turn.pressure.set, "protect free RAM"),
        ):
            with self.subTest(error=error):
                stream = self.stream()
                with self.assertRaisesRegex(qwen4.StreamError, error):
                    next(stream)
                self.assertIsNone(self.turn.deadline)

    def test_success_still_delivers_live_and_final_statistics(self):
        first, last, done = self.stream(large=True)
        self.assertEqual(first["timings"]["predicted_n"], 5)
        self.assertEqual(first["message"]["content"] + last["message"]["content"], "Part end")
        self.assertTrue(done["done"])
        self.assertEqual(done["timings"], {"predicted_n": 7, "predicted_ms": 200})
        self.assertEqual(self.requests, [COUNT, CHAT])
        self.assertIsNone(self.turn.deadline)
