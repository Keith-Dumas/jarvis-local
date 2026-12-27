"""Guest-only deadline negotiation and bounded text recovery. No real SSH or model."""

import importlib.util
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import agent_nodes as nodes
from jarvis.streaming import Cancelled

BRIDGE = Path(__file__).resolve().parents[1] / "deploy/agents/worker.py"
spec = importlib.util.spec_from_file_location("deadline_worker", BRIDGE)
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)
ASK = dict(type="ask", prompt="Synthetic request.", limit=8192)
RESULT = dict(
    error="time_limit",
    draft="Visible text.",
    context_tokens=16384,
    token_limit=7400,
    prompt_tokens=8952,
)


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(worker, "ROOT", home))
        self.registry = nodes.Registry(SimpleNamespace(home=home))
        self.registry.root.mkdir(mode=0o700)
        self.item = dict(
            id="test",
            target="test@192.168.1.2",
            label="Synthetic",
            profile="qwen4-35-iq3",
            expires=int(time.time()) + 36000,
            enabled=True,
        )
        nodes.save(self.registry.root, self.item)
        (self.registry.root / "test.key").touch(mode=0o600)
        (home / "profile").write_text(f"qwen4-35-iq3 {self.item['expires']}")
        with patch.object(worker, "call", return_value=dict(status="ok")):
            self.health = worker.answer(dict(type="health"))
            self.assertIs(self.health["guest_deadline"], True)
            self.health["context_tokens"] = 16384
        self.cancel = threading.Event()
        self.available = self.enterContext(patch.object(self.registry, "_rows"))
        self.exchange = self.enterContext(patch.object(nodes, "exchange"))
        self.install()
        self.now = 300.0
        clock = SimpleNamespace(time=time.time, monotonic=lambda: self.now)
        self.enterContext(patch.object(nodes, "time", clock))
        self.delay = 0
        self.result = RESULT
        self.exchange.side_effect = self.run_worker

    def install(self):
        self.exchange.side_effect = None
        self.exchange.return_value = self.health, 50, 100
        row = self.registry._health(self.item)
        self.assertTrue(row["online"])
        self.available.return_value = [row]
        self.exchange.reset_mock()
        self.exchange.side_effect = self.run_worker

    def run_worker(self, root, item, request, cancel, timeout):
        elapsed = request.get("guest_ms", 0) / 1000
        self.now += elapsed + self.delay
        return self.result, 50, 100

    def ask(self, deadline_s=120, allow=True):
        return self.registry.ask(
            "test",
            ASK["prompt"],
            self.cancel,
            ASK["limit"],
            allow_partial=allow,
            deadline=None if deadline_s is None else self.now + deadline_s,
        )

    def test_partial_has_a_time_label_and_no_invented_decode_statistics(self):
        result = self.ask()
        request = self.exchange.call_args.args[2]
        self.assertEqual(
            request, dict(ASK, context_tokens=16384, guest_ms=115000, reasoning_effort="low")
        )
        self.assertTrue(result["partial"])
        self.assertEqual(result["answer"], "Visible text.")
        self.assertEqual(result["limit_reason"], "time")
        self.assertEqual(result["token_limit"], 7400)
        self.assertNotIn("generated_tokens", result)
        self.assertIsNone(result.get("tokens_per_second"))

    def test_four_hour_maximum_applies_to_negotiated_deadlines_only(self):
        self.assertEqual(nodes.MAX_GUEST_MS, worker.MAX_GUEST_MS)
        self.ask(86400)
        self.assertEqual(self.exchange.call_args.args[2]["guest_ms"], 14400000)
        self.result = dict(context_tokens=16384, token_limit=8192, prompt_tokens=100, answer="OK")
        for allow in (True, False):
            self.assertEqual(self.ask(None, allow=allow)["answer"], "OK")
            self.assertNotIn("guest_ms", self.exchange.call_args.args[2])
            self.assertEqual(self.exchange.call_args.args[4], nodes.MAX_GENERATION_SECONDS + 20)

    def test_legacy_workers_and_unknown_versions_receive_no_new_fields(self):
        self.health.pop("reasoning_control")
        for unsupported in (None, "true", 1, False):
            self.health["guest_deadline"] = unsupported
            self.install()
            self.result = dict(
                context_tokens=16384, token_limit=8192, prompt_tokens=100, answer="OK"
            )
            self.assertEqual(self.ask()["answer"], "OK")
            self.assertEqual(self.exchange.call_args.args[2], dict(ASK, context_tokens=16384))
            self.result = RESULT
            with self.assertRaises(ValueError):
                self.ask()

    def test_no_guest_deadline_without_explicit_text_only_consent(self):
        with self.assertRaises(ValueError):
            self.ask(allow=False)
        for value in (float("nan"), float("inf"), -float("inf")):
            with self.assertRaises(ValueError):
                self.ask(value)
        with self.assertRaises(nodes.WorkerTimeout):
            self.ask(0)
        self.exchange.assert_not_called()
        for invalid in (None, -1, 0, 14400001, "200", True, 3.7):
            with self.assertRaises(ValueError):
                worker.answer(dict(ASK, guest_ms=invalid))

    def test_early_or_late_timeout_claim_and_empty_text_cannot_become_answers(self):
        self.delay = -10
        with self.assertRaises(ValueError):
            self.ask()
        self.delay = 6
        with self.assertRaises(nodes.WorkerTimeout):
            self.ask()
        self.delay = 0
        self.result = dict(RESULT, draft="")
        with self.assertRaises(nodes.WorkerTimeout):
            self.ask()

    def test_cancel_even_during_final_transfer_never_returns_a_draft(self):
        def end(*args):
            result = self.run_worker(*args)
            self.cancel.set()
            return result

        self.exchange.side_effect = end
        with self.assertRaises(Cancelled):
            self.ask()

    def test_timed_drafts_still_enforce_the_exact_schema_and_context_limits(self):
        for malformed in (
            dict(tokens=7400),
            dict(prompt_tokens=8950),
            dict(context_tokens=32768),
            dict(answer="Not a draft"),
            dict(token_limit=7399),
            dict(draft="<think>private"),
            dict(draft='{"request":{"name":"list_files","arguments":{}}}'),
            dict(draft="<tool_call>unsafe"),
            dict(draft="bad\x00text"),
            dict(draft="x" * 65537),
        ):
            with self.subTest(changed=list(malformed)), self.assertRaises(ValueError):
                self.result = dict(RESULT, **malformed)
                self.ask()

    def test_malformed_or_tool_events_discard_all_prior_text(self):
        prefix = b'data: {"choices":[{"delta":{"content":"Prior answer"}}]}\n'
        for choice in (
            dict(delta={"role": "system"}),
            dict(delta={"content": "x" * 120}),
            dict(delta={"tool_calls": [{"index": 0}]}),
            dict(delta={"function_call": {}}),
            dict(delta={"refusal": "denied"}),
            dict(delta={}, finish_reason="blocked"),
            dict(delta={}, finish_reason="tool_calls"),
        ):
            frame = b"data: " + json.dumps(dict(choices=[choice])).encode() + b"\n"
            with self.assertRaises(ValueError):
                worker._read_stream(io.BytesIO(prefix + frame), time.monotonic() + 2, 50)
        for fragment in (b"", b"bad\n", b"data: [DONE]\n", b"data: {bad}\n", b"x" * 1048577):
            with self.assertRaises(ValueError):
                worker._read_stream(io.BytesIO(prefix + fragment), time.monotonic() + 2, 50)
