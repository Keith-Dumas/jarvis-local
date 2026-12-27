"""Exercise context negotiation end to end with local synthetic model replies."""

import importlib.util
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import agent_nodes as nodes
from jarvis.reasoning import save_effort

BRIDGE = Path(__file__).resolve().parents[1] / "deploy/agents/worker.py"
spec = importlib.util.spec_from_file_location("context_worker", BRIDGE)
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


class WorkerContextTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.home / "run").mkdir()
        self.setting = self.home / "context_tokens"
        self.enterContext(patch.object(worker, "ROOT", self.home))
        self.enterContext(patch.object(worker, "SOCKET", self.home / "run/model.sock"))
        self.expires = int(time.time()) + 600
        (self.home / "profile").write_text(f"nine {self.expires}\n")
        self.registry = nodes.Registry(SimpleNamespace(home=self.home))
        self.registry.root.mkdir(mode=0o700)
        self.item = dict(
            id="cedar",
            label="Synthetic",
            target="test@192.168.1.2",
            enabled=True,
            profile="nine",
            expires=self.expires,
        )
        nodes.save(self.registry.root, self.item)
        (self.registry.root / "cedar.key").touch(mode=0o600)
        self.calls = []
        self.wire = []
        self.slot = 8192
        self.count = 120
        self.finish = "stop"
        self.enterContext(patch.object(worker, "call", side_effect=self.backend))
        self.enterContext(patch.object(nodes, "exchange", side_effect=self.exchange))

    def backend(self, path, body=None):
        self.calls.append((path, body))
        if path == "/props":
            return dict(default_generation_settings=dict(n_ctx=self.slot))
        if path == "/health":
            return dict(status="ok")
        if path == worker.COUNT_PATH:
            return dict(object="response.input_tokens", input_tokens=self.count)
        self.assertEqual(path, "/v1/chat/completions")
        tokens = body["max_tokens"] if self.finish == "length" else 4
        return dict(
            choices=[dict(finish_reason=self.finish, message=dict(content="Synthetic reply"))],
            timings=dict(predicted_n=tokens, predicted_per_second=10, prompt_n=self.count),
        )

    def exchange(self, root, item, request, cancel, timeout):
        self.wire.append(request)
        return worker.answer(request), 1, 2

    def install(self, size):
        self.setting.write_text(f"{size}\n")
        self.setting.chmod(0o600)
        self.slot = size
        self.registry._invalidate_health("cedar")

    def ask(self, limit=8192):
        return self.registry.ask(
            "cedar", "Synthetic prompt", threading.Event(), limit=limit, allow_partial=True
        )

    def test_legacy_protocol_is_identical_in_both_directions(self):
        # Legacy health replies predate both effort selection and extended slots.
        health = worker.answer({"type": "health"})
        self.assertIs(health.pop("reasoning_control"), True)
        with patch.object(nodes, "exchange", return_value=(health, 1, 2)):
            self.assertNotIn("context_tokens", self.registry.describe()[0])
        self.assertEqual(self.ask()["token_limit"], 8192 - 32 - self.count)
        legacy = dict(type="ask", prompt="Synthetic prompt", limit=8192)
        self.assertEqual(self.wire[-1], legacy)
        self.assertNotIn("/props", [path for path, _ in self.calls])
        self.install(32768)
        reply = worker.answer(legacy)
        self.assertNotIn("context_tokens", reply)
        self.assertEqual(reply["token_limit"], 8192 - 32 - self.count)

    def test_effort_is_selected_per_ask_even_with_a_cached_probe(self):
        self.assertEqual(nodes.MIN_REASONING_REPLY, worker.MIN_REASONING_REPLY)
        self.assertEqual(nodes.REASONING_PROFILES, worker.REASONING_PROFILES)
        self.assertTrue(self.registry.describe()[0]["reasoning_control"])
        self.ask()
        self.assertEqual(self.wire[-1]["reasoning_effort"], "low")
        self.assertEqual(self.calls[-1][1]["reasoning_budget_tokens"], 256)
        save_effort(self.home, "high")
        self.ask()
        self.assertEqual(self.wire[-1]["reasoning_effort"], "high")
        self.assertEqual(self.calls[-1][1]["reasoning_budget_tokens"], 1024)
        self.assertNotIn("reasoning_effort", self.calls[-1][1])  # Qwen 3.5 template
        self.assertEqual(self.wire.count({"type": "health"}), 1)

    def test_effort_cannot_replace_a_token_limit_or_smuggle_request_fields(self):
        request = dict(type="ask", prompt="Synthetic prompt", limit=512)
        for invalid in ("", "auto", "LOW", "max", "high ", 1, True, None, [], {}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                worker.answer(dict(request, reasoning_effort=invalid))
        for field in ("reasoning_budget_tokens", "reasoning_control", "chat_template_kwargs"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                worker.answer(dict(request, reasoning_effort="low", **{field: 9999}))
        self.assertEqual(self.calls, [])

    def test_guest_deadline_and_high_effort_share_one_bounded_reply(self):
        save_effort(self.home, "high")
        self.install(32768)
        reply = dict(
            choices=[
                dict(
                    finish_reason="stop",
                    message=dict(content="Visible reply", reasoning_content="Hidden draft"),
                )
            ],
        )
        end = time.monotonic() + 120
        with patch.object(worker, "_stream_chat", return_value=reply) as stream:
            result = self.registry.ask(
                "cedar",
                "Synthetic prompt",
                threading.Event(),
                4096,
                allow_partial=True,
                deadline=end,
            )
        request, deadline, _ = stream.call_args.args
        self.assertLess(deadline, end)
        self.assertEqual(self.wire[-1]["reasoning_effort"], "high")
        self.assertEqual(request["reasoning_budget_tokens"], 1024)
        self.assertEqual(request["max_tokens"], result["token_limit"])
        self.assertEqual(result["token_limit"], 4096)
        self.assertEqual(result["answer"], "Visible reply")
        self.assertNotIn("Hidden draft", str(result))

    def test_old_and_unknown_capabilities_do_not_receive_an_effort(self):
        health = worker.answer({"type": "health"})
        health.pop("reasoning_control")
        for extra in ({}, *({"reasoning_control": x} for x in (False, "yes", 1, None, []))):
            self.registry._invalidate_health("cedar")
            with patch.object(nodes, "exchange", return_value=(dict(health, **extra), 1, 2)):
                self.assertNotIn("reasoning_control", self.registry.describe()[0])
            with patch.object(nodes, "get_effort", return_value="high") as choice:
                self.ask(limit=192)
                choice.assert_not_called()
            self.assertNotIn("reasoning_effort", self.wire[-1])
            self.assertFalse(self.calls[-1][1]["chat_template_kwargs"]["enable_thinking"])
            self.assertNotIn("reasoning_budget_tokens", self.calls[-1][1])

    def test_only_supported_profiles_negotiate_and_only_qwen4_gets_template_effort(self):
        for profile in worker.PROFILES:
            with self.subTest(profile=profile):
                (self.home / "profile").write_text(f"{profile} {self.expires}\n")
                nodes.save(self.registry.root, dict(self.item, profile=profile))
                row = self.registry.describe()[0]
                enabled = profile in worker.REASONING_PROFILES
                self.assertEqual(row.get("reasoning_control", False), enabled)
                with patch.object(nodes, "get_effort", return_value="high"):
                    self.ask(limit=192)
                request = self.calls[-1][1]
                self.assertIs(request["chat_template_kwargs"]["enable_thinking"], enabled)
                self.assertEqual(request.get("reasoning_budget_tokens"), 64 if enabled else None)
                self.assertEqual(
                    request.get("reasoning_effort"), "high" if profile in worker.TWO_SHARD else None
                )
                if not enabled:
                    self.assertNotIn("reasoning_effort", self.wire[-1])
                    with self.assertRaises(ValueError):
                        worker.answer(dict(self.wire[-1], reasoning_effort="high"))
                    # A generic skill or spoofed feature cannot extend this profile.
                    health = dict(worker.answer({"type": "health"}), reasoning_control=True)
                    with patch.object(nodes, "exchange", return_value=(health, 1, 2)):
                        self.assertNotIn(
                            "reasoning_control",
                            self.registry._health(dict(self.item, profile=profile)),
                        )

    def test_reasoning_budget_scales_after_fitting_and_keeps_drafts_bounded(self):
        profile = "qwen4-35-iq4-cpu"
        (self.home / "profile").write_text(f"{profile} {self.expires}\n")
        nodes.save(self.registry.root, dict(self.item, profile=profile))
        self.install(16384)
        for effort, maximum in (("low", 256), ("high", 1024)):
            for limit in (127, 128, 192, 300, 1024, 8192):
                with (
                    self.subTest(effort=effort, limit=limit),
                    patch.object(nodes, "get_effort", return_value=effort),
                ):
                    self.ask(limit)
                    count, generation = self.calls[-2:]
                    self.assertEqual(count[0], worker.COUNT_PATH)
                    turn = generation[1]
                    self.assertEqual(turn["max_tokens"], limit)
                    self.assertEqual(count[1].get("reasoning_effort"), turn.get("reasoning_effort"))
                    if limit < 128:
                        self.assertFalse(turn["chat_template_kwargs"]["enable_thinking"])
                        self.assertNotIn("reasoning_effort", turn)
                        self.assertNotIn("reasoning_budget_tokens", turn)
                    else:
                        self.assertEqual(turn["reasoning_effort"], effort)
                        self.assertEqual(turn["reasoning_budget_tokens"], min(maximum, limit // 3))
        self.count = 16384 - 32 - 512
        self.finish = "length"
        with patch.object(nodes, "get_effort", return_value="high"):
            reply = self.ask()
        self.assertTrue(reply["partial"])
        self.assertEqual(reply["token_limit"], 512)
        self.assertEqual(self.calls[-1][1]["reasoning_budget_tokens"], 170)

    def test_negotiated_window_and_exact_reductions_apply_to_answers_and_drafts(self):
        for size in (16384, 32768):
            self.install(size)
            row = self.registry.describe()[0]
            self.assertEqual(row["context_tokens"], size)
            self.assertEqual(row["draft_tokens"], 8192)
            for self.finish in ("stop", "length"):
                for limit in (8192, 1100, 512):
                    with self.subTest(size=size, finish=self.finish, limit=limit):
                        self.count = size - 32 - limit
                        reply = self.ask()
                        self.assertEqual(reply["token_limit"], limit)
                        self.assertEqual(reply["prompt_tokens"], self.count)
                        self.assertEqual(reply.get("partial", False), self.finish == "length")
                        self.assertEqual(self.wire[-1]["context_tokens"], size)
                        self.assertEqual(self.calls[-1][1]["max_tokens"], limit)
            self.count = size - 32 - 511
            with self.assertRaises(nodes.ContextLimit):
                self.ask()
            self.assertEqual(self.calls[-1][0], worker.COUNT_PATH)
            with self.assertRaises(ValueError):
                self.ask(8193)
            with self.assertRaises(ValueError):
                worker.answer(dict(self.wire[-1], limit=8193))

    def test_qwen4_gets_strict_json_guidance_without_changing_existing_models(self):
        self.install(32768)
        self.ask()
        previous = self.calls[-1][1]["messages"][0]["content"]
        self.assertNotIn("raw valid JSON", previous)
        profile = "qwen4-35-iq3"
        (self.home / "profile").write_text(f"{profile} {self.expires}\n")
        nodes.save(self.registry.root, dict(self.item, profile=profile))
        self.assertEqual(self.ask()["token_limit"], 8192)
        call = self.calls[-1][1]
        self.assertEqual(call["messages"][0]["content"], previous + worker.JSON_GUIDE)
        self.assertTrue(call["chat_template_kwargs"]["enable_thinking"])
        self.ask(limit=300)
        self.assertTrue(self.calls[-1][1]["chat_template_kwargs"]["enable_thinking"])
        self.assertEqual(self.calls[-1][1]["reasoning_budget_tokens"], 100)
        worker.answer(dict(type="ask", prompt="Legacy hub.", limit=300))
        self.assertFalse(self.calls[-1][1]["chat_template_kwargs"]["enable_thinking"])

    def test_cascade_negotiates_cpu_slot_without_changing_reply_ceiling(self):
        profile = "cascade30-heretic"
        (self.home / "profile").write_text(f"{profile} {self.expires}\n")
        nodes.save(self.registry.root, dict(self.item, profile=profile))
        for size in (16384, 32768):
            self.install(size)
            health = self.registry.describe()[0]
            self.assertTrue(health["online"])
            self.assertEqual(health["context_tokens"], size)
            self.assertEqual(health["model"], nodes.PROFILES[profile])
            self.count = size - 32 - 8192
            self.assertEqual(self.ask()["token_limit"], 8192)
            self.assertTrue(self.calls[-1][1]["chat_template_kwargs"]["enable_thinking"])

    def test_file_is_private_single_link_exact_format_and_profile_limited(self):
        self.assertEqual(nodes.EXTENDED_CONTEXT, worker.EXTENDED_CONTEXT)
        self.install(16384)
        for profile in worker.EXTENDED_CONTEXT:
            self.assertEqual(worker.context_size(profile), 16384)
        with self.assertRaises(ValueError):
            worker.context_size("tiny2")
        for raw in (b"8192\n", b"65536\n", b"16384", b"+16384", b"16384 ", b"16384\n\n"):
            self.setting.write_bytes(raw)
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                worker.context_size("nine")
        self.install(32768)
        self.setting.chmod(0o644)
        with self.assertRaises(ValueError):
            worker.context_size("nine")
        self.setting.chmod(0o400)
        self.assertEqual(worker.context_size("nine"), 32768)
        self.home.chmod(0o750)
        with self.assertRaises(ValueError):
            worker.context_size("nine")
        self.home.chmod(0o700)
        with patch.object(worker.os, "getuid", return_value=os.getuid() + 1):
            with self.assertRaises(ValueError):
                worker.context_size("nine")
        other = self.home / "other"
        other.hardlink_to(self.setting)
        with self.assertRaises(ValueError):
            worker.context_size("nine")
        self.setting.unlink()
        self.setting.symlink_to(other)
        with self.assertRaises(ValueError):
            worker.context_size("nine")
        self.setting.unlink()
        os.mkfifo(self.setting, mode=0o600)
        with self.assertRaises(ValueError):
            worker.context_size("nine")

    def test_unrecognized_health_or_wrong_slot_is_unavailable(self):
        health = worker.answer(dict(type="health"))
        for size, draft in (
            (True, 8192),
            (None, 8192),
            (8192, 8192),
            ("16384", 8192),
            (16384.0, 8192),
            (65536, 8192),
            (16384, 16384),
            (16384, 8192.0),
        ):
            invalid = dict(health, context_tokens=size, draft_tokens=draft)
            with patch.object(nodes, "exchange", return_value=(invalid, 1, 2)):
                self.assertFalse(self.registry._health(self.item)["online"])
        with self.assertRaises(ValueError):
            nodes._context("tiny2", dict(health, context_tokens=16384))
        self.install(16384)
        for self.slot in (8192, 32768, 16384.0, True):
            self.assertFalse(self.registry._health(self.item)["online"])
        self.slot = 16384
        self.assertTrue(self.registry.describe()[0]["online"])
        self.slot = 8192
        with self.assertRaises(ValueError):
            self.ask()
        self.assertEqual(self.calls[-1][0], "/props")

    def test_forged_replies_cannot_change_the_window_or_shrink_a_limit(self):
        self.install(16384)
        valid = dict(answer="OK", token_limit=8192, prompt_tokens=120, context_tokens=16384)
        for invalid in (
            {"context_tokens": 32768},
            {"context_tokens": 16384.0},
            {"prompt_tokens": 8192},
            {"prompt_tokens": True},
            {"token_limit": 8193},
            {"token_limit": 4096, "prompt_tokens": 8192 - 4096 - 32},
        ):
            self.assertTrue(self.registry.describe()[0]["online"])
            with patch.object(nodes, "exchange", return_value=(dict(valid, **invalid), 1, 2)):
                with self.assertRaises(ValueError):
                    self.ask()
        for missing in ("context_tokens", "token_limit", "prompt_tokens"):
            self.assertTrue(self.registry.describe()[0]["online"])
            forged = dict(valid)
            del forged[missing]
            with patch.object(nodes, "exchange", return_value=(forged, 1, 2)):
                with self.assertRaises(ValueError):
                    self.ask()
        self.setting.unlink()
        self.registry._invalidate_health("cedar")
        self.assertNotIn("context_tokens", self.registry.describe()[0])
        with patch.object(nodes, "exchange", return_value=(valid, 1, 2)):
            with self.assertRaises(ValueError):
                self.ask()

    def test_model_flags_are_limited_to_the_selected_profile_and_slot(self):
        for profile, size in (
            ("nine", 8192),
            ("nine", 16384),
            ("nine", 32768),
            ("qwen4-35-iq3", 16384),
            ("qwen4-35-iq4-cpu", 32768),
            ("gemma12-heretic", 32768),
            ("cascade30-heretic", 16384),
            ("cascade30-heretic", 32768),
        ):
            (self.home / "profile").write_text(f"{profile} {self.expires}\n")
            if size > 8192:
                self.install(size)
            with (
                patch.object(worker.subprocess, "Popen") as launch,
                patch.object(worker.time, "time", side_effect=[self.expires - 1, self.expires]),
            ):
                launch.return_value.poll.return_value = None
                worker.serve()
                args = launch.call_args.args[0]
            self.assertEqual(args[args.index("-c") + 1], str(size))
            if profile == "cascade30-heretic":
                self.assertIn("--no-repack", args)
                self.assertEqual(args[args.index("--reasoning") + 1], "auto")
            for flag, setting in (("-ctk", "q8_0"), ("-ctv", "q8_0"), ("-fa", "on")):
                if (profile == "nine" and size == 32768) or profile == "qwen4-35-iq3":
                    self.assertEqual(args[args.index(flag) + 1], setting)
                else:
                    self.assertNotIn(flag, args)
