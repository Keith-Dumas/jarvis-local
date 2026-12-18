"""Synthetic native preflight. The real runner and its files stay untouched."""

import json
import random
import threading
import unittest
from io import BytesIO
from unittest.mock import patch

from jarvis import qwen4


class TokenCountTests(unittest.TestCase):
    def test_count_compact_ids_without_object_expansion(self):
        randomizer = random.Random(531)
        cases = [[0], [1, 0, 432], [2147483647], list(range(2000))]
        cases.extend(
            [randomizer.randrange(250000) for _ in range(randomizer.randrange(1, 300))]
            for _ in range(40)
        )
        for tokens in cases:
            raw = json.dumps({"tokens": tokens}, separators=(",", ":")).encode()
            with patch.object(qwen4.json, "loads", side_effect=AssertionError("expanded IDs")):
                self.assertEqual(qwen4._token_count(raw), len(tokens))

    def test_noncompact_and_metadata(self):
        raw = b'{ "meta":"[1,2,3,4]", "tokens": [ 42, 0, 12 ], "extra": [1] }'
        self.assertEqual(qwen4._token_count(raw), 3)

    def test_empty_and_nonnumeric_ids(self):
        for value in ([], {}, [True], [3.3], [[11]], [1, "2,3"], None, ["0"]):
            with self.subTest(value=value):
                self.assertIsNone(qwen4._token_count(json.dumps({"tokens": value}).encode()))

    def test_invalid_json_is_never_counted(self):
        for broken in [b"0,02", b"12,", b",4", b"0,,3", b"111x", b"4 44", b"5," * 150000]:
            with self.assertRaises(ValueError):
                qwen4._token_count(b'{"tokens":[' + broken + b"]}")
        for broken in [b'{"tokens":[99]', b'{"tokens":[1]}{"tokens":[4]}']:
            with self.assertRaises(ValueError):
                qwen4._token_count(broken)


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.turn = qwen4.ModelTurn(
            threading.Event(), context=131072, response_tokens=4096, timeout=10
        )
        self.turn.window = 16384
        self.turn.address = "simulated"
        self.sample = 'Søme {"words":"✨"}\n' * 1000
        self.messages = [{"role": "user", "content": self.sample}]
        self.routes = {
            "/apply-template": json.dumps({"prompt": self.sample}).encode(),
            "/tokenize": b'{"tokens":[0,1,7,23458]}',
            "/v1/chat/completions": (
                b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
                b"data: [DONE]\n\n"
            ),
        }
        self.requests = {}
        self.enterContext(patch.object(qwen4, "UnixHTTP", lambda *_: self))
        self.enterContext(patch.object(self.turn, "_runner", side_effect=AssertionError("reload")))

    def request(self, method, route, body, headers):
        self.assertNotIn(route, self.requests)
        self.assertEqual(method, "POST")
        self.route = route
        self.requests[route] = body

    def getresponse(self):
        response = BytesIO(self.routes[self.route])
        response.status = 200
        return response

    def close(self):
        pass

    def test_reuse_exact_wire_body_once_and_release_before_first_token(self):
        stream = self.turn.chat_stream(self.messages)
        self.addCleanup(stream.close)
        self.assertEqual(next(stream)["message"]["content"], "ok")
        self.assertIs(self.requests["/apply-template"], self.requests["/v1/chat/completions"])
        self.assertEqual(json.loads(self.requests["/apply-template"])["messages"], self.messages)
        self.assertEqual(
            json.loads(self.requests["/tokenize"]),
            {"content": self.sample, "parse_special": True, "add_special": True},
        )
        self.assertEqual(self.turn.window, 16384)
        self.assertNotIn("payload", stream.gi_frame.f_locals)
        self.assertTrue(next(stream)["done"])

    def test_small_request_goes_directly_to_model(self):
        self.assertTrue(
            list(self.turn.chat_stream([{"role": "user", "content": "hello"}]))[-1]["done"]
        )
        self.assertEqual(list(self.requests), ["/v1/chat/completions"])

    def test_invalid_tokenizer_falls_back_to_conservative_window(self):
        self.routes["/tokenize"] = b'{"tokens":[1,2,]}'
        with patch.object(self.turn, "_grow") as grow:
            list(self.turn.chat_stream(self.messages))
            self.assertEqual(grow.call_args.args[0], 32768)

    def test_completely_full_window_does_not_generate(self):
        self.routes["/tokenize"] = b'{"tokens":[' + b"1," * 127000 + b"2]}"
        with self.assertRaisesRegex(qwen4.StreamError, "Shorten the input"):
            list(self.turn.chat_stream(self.messages))
        self.assertNotIn("/v1/chat/completions", self.requests)
