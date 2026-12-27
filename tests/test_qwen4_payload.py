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
        self.count_path = "/v1/chat/completions/input_tokens"
        self.requests = {}
        self.enterContext(patch("jarvis.reasoning.get_effort", return_value="low"))
        self.enterContext(patch.object(qwen4, "UnixHTTP", lambda *_: self))
        self.enterContext(patch.object(self.turn, "_runner", side_effect=AssertionError("reload")))

    def request(self, method, route, body, headers):
        self.assertNotIn(route, self.requests)
        self.assertEqual(method, "POST")
        self.route = route
        self.requests[route] = body

    def getresponse(self):
        response = BytesIO(self.routes.get(self.route, b""))
        response.status = 200 if self.route in self.routes else 404
        return response

    def close(self):
        pass

    def test_native_count_only_reuses_chat_body_with_tool_schema_and_utf8(self):
        self.routes[self.count_path] = b'{"object":"response.input_tokens","input_tokens":10123}'
        tools = [{"type": "function", "function": {"name": "search", "parameters": {}}}]
        self.assertTrue(list(self.turn.chat_stream(self.messages, tools))[-1]["done"])
        self.assertEqual(list(self.requests), [self.count_path, "/v1/chat/completions"])
        request = self.requests[self.count_path]
        self.assertIs(request, self.requests["/v1/chat/completions"])
        body = json.loads(request)
        self.assertEqual(body["messages"], self.messages)
        self.assertEqual(body["tools"], tools)
        self.assertEqual(body["reasoning_effort"], "low")
        self.assertEqual(body["reasoning_budget_tokens"], 320)
        self.assertNotIn("chat_template_kwargs", body)
        self.assertEqual(self.turn.window, 16384)

    def test_workspace_reasoning_survives_tool_schema(self):
        self.routes[self.count_path] = b'{"object":"response.input_tokens","input_tokens":10123}'
        tools = [{"type": "function", "function": {"name": "write_file", "parameters": {}}}]
        list(self.turn.chat_stream(self.messages, tools, greedy=True, reason=True))
        body = json.loads(self.requests[self.count_path])
        self.assertEqual(body["tools"], tools)
        self.assertEqual(body["temperature"], 0)
        self.assertEqual(body["reasoning_effort"], "low")
        self.assertNotIn("chat_template_kwargs", body)

    def test_reply_budgets_preserve_visible_tokens_and_small_tool_requests(self):
        tools = [{"type": "function", "function": {"name": "search", "parameters": {}}}]
        for limit, effort, budget in (
            (1, "low", None),
            (63, "high", None),
            (64, "low", 32),
            (128, "low", 64),
            (255, "high", 127),
            (256, "low", 128),
            (640, "low", 320),
            (1024, "high", 512),
            (8192, "high", 1024),
        ):
            with self.subTest(limit=limit, effort=effort):
                self.requests.clear()
                self.turn.response_tokens = limit
                list(
                    self.turn.chat_stream(
                        [{"role": "user", "content": "hello"}], tools, reason=effort
                    )
                )
                request = json.loads(self.requests["/v1/chat/completions"])
                self.assertEqual(request["max_tokens"], limit)
                self.assertEqual(request["tools"], tools)
                if budget is None:
                    self.assertNotIn("reasoning_effort", request)
                    self.assertNotIn("reasoning_budget_tokens", request)
                    self.assertFalse(request["chat_template_kwargs"]["enable_thinking"])
                else:
                    self.assertEqual(request["reasoning_effort"], effort)
                    self.assertEqual(request["reasoning_budget_tokens"], budget)

    def test_high_budget_tracks_available_room_after_token_count(self):
        self.turn.fit_reply = True
        self.turn._launch_capacity = 16384
        self.routes[self.count_path] = b'{"object":"response.input_tokens","input_tokens":16063}'
        list(self.turn.chat_stream(self.messages, reason="high"))
        before = json.loads(self.requests[self.count_path])
        after = json.loads(self.requests["/v1/chat/completions"])
        self.assertEqual(before["reasoning_budget_tokens"], 1024)
        self.assertEqual(after, {**before, "reasoning_budget_tokens": 160, "max_tokens": 321})
        self.assertEqual(self.turn.response_tokens, 4096)
        self.assertEqual(self.turn.last_reply_limit, 321)

    def test_invalid_effort_cannot_reach_server(self):
        with self.assertRaisesRegex(qwen4.StreamError, "Low or High"):
            list(self.turn.chat_stream(self.messages, reason="unknown"))
        self.assertFalse(self.requests)

    def test_native_count_guards_overflow_before_generation(self):
        self.routes[self.count_path] = b'{"input_tokens":127001,"object":"response.input_tokens"}'
        with self.assertRaisesRegex(qwen4.StreamError, "Shorten the input"):
            list(self.turn.chat_stream(self.messages, reason=True))
        self.assertEqual(list(self.requests), [self.count_path])
        self.assertEqual(json.loads(self.requests[self.count_path])["reasoning_effort"], "low")

    def test_native_count_rejects_malformed_or_unbounded_responses(self):
        valid = b'{"object":"response.input_tokens","input_tokens":42}'
        for invalid in (
            b"",
            b"[]",
            b'{"input_tokens":42}',
            valid + b" " * 512,
            valid.replace(b"42", b"0"),
            valid.replace(b"42", b"-3"),
            valid.replace(b"42", b"true"),
            valid.replace(b"42", b"3.5"),
            valid.replace(b"42", b'"42"'),
            valid.replace(b"response.", b"other."),
            valid[:-1] + b',"input_tokens":1}',
            valid[:-1],
        ):
            with self.subTest(invalid=invalid):
                self.requests.clear()
                self.routes[self.count_path] = invalid
                self.assertIsNone(self.turn._prompt_tokens(b"{}"))
                self.assertEqual(list(self.requests), [self.count_path])
        self.requests.clear()
        self.routes[self.count_path] = valid
        self.assertEqual(self.turn._prompt_tokens(b"{}"), 42)

    def test_fallback_remembers_unsupported_route_for_one_runner_only(self):
        self.assertEqual(self.turn._prompt_tokens(b"{}"), 4)
        self.assertEqual(list(self.requests), [self.count_path, "/apply-template", "/tokenize"])
        self.routes[self.count_path] = b'{"object":"response.input_tokens","input_tokens":71}'
        self.requests.clear()
        self.assertEqual(self.turn._prompt_tokens(b"{}"), 4)
        self.assertEqual(list(self.requests), ["/apply-template", "/tokenize"])
        self.turn.address = "replacement"
        self.requests.clear()
        self.assertEqual(self.turn._prompt_tokens(b"{}"), 71)
        self.assertEqual(list(self.requests), [self.count_path])
        self.requests.clear()
        self.assertEqual(self.turn._prompt_tokens(b"{}", legacy=True), 4)
        self.assertEqual(list(self.requests), ["/apply-template", "/tokenize"])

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
