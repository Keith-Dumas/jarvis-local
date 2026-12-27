import json
import os
import tempfile
import threading
import time
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from jarvis import qwen4, reasoning
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.model_controls import save_policy
from jarvis.ollama import OllamaClient
from jarvis.routing import ModelRouter
from jarvis.streaming import Cancelled, StreamError
from jarvis.tools import TOOL_DEFINITIONS

FAKE_RUNNER = """#!/usr/bin/python3
import json, os, socketserver, sys, time
from pathlib import Path
from http.server import BaseHTTPRequestHandler
from sys import argv

folder = Path(argv[argv.index("-m") + 1]).parent
address = argv[argv.index("--host") + 1]
(folder / "launch.json").write_text(json.dumps({"address": address, "pid": os.getpid(), "args": argv[1:]}))
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        # The normal access logger expects a TCP peer address.
        pass
    def do_GET(self):
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        (folder / "incoming.json").write_text(json.dumps(body))
        with (folder / "request-launches.txt").open("a") as launches:
            launches.write(address + chr(10))
        if body["messages"][-1]["content"] == "stall":
            time.sleep(15)
        self.send_response(200)
        self.end_headers()
        frames = [({"role": "assistant", "content": None}, None), ({"content": "Cedar"}, None), ({}, "stop")]
        last = body["messages"][-1]
        if last["content"] == "Limited fixture":
            frames = [({"content": "Partial"}, None), ({"content": " draft"}, "length")]
        if last["role"] == "user" and last["content"].startswith("Save the cedar fixture"):
            arguments = {"path": "cedar.txt", "content": "Birch"}
            if last["content"].endswith("unknown field"):
                arguments["unknown"] = "value"
            if last["content"].endswith("wrong type"):
                arguments["overwrite"] = "true"
            frames = [
                ({"tool_calls": [{"index": 0, "type": "function", "function": {"name": "write_file", "arguments": "{"}}]}, None),
                ({"tool_calls": [{"index": 0, "function": {"arguments": json.dumps(arguments)[1:]}}]}, None),
                ({}, "tool_calls"),
            ]
        if last["role"] == "tool":
            call = body["messages"][-2]["tool_calls"][0]
            assert last["tool_call_id"] == call["id"]
            assert json.loads(call["function"]["arguments"])["path"] == "cedar.txt"
            frames = [({"content": "Saved." if json.loads(last["content"])["ok"] else "Denied."}, None), ({}, "stop")]
        for delta, reason in frames:
            data = json.dumps({"choices": [{"delta": delta, "finish_reason": reason}]})
            self.wfile.write(("data: " + data + "\\n\\n").encode())
        self.wfile.write(b"data: [DONE]\\n\\n")
with socketserver.UnixStreamServer(address, Handler) as server:
    server.serve_forever()
"""


class Qwen4Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.runner = self.root / "runtime/llama-server"
        self.runner.parent.mkdir()
        self.runner.write_text(FAKE_RUNNER)
        self.runner.chmod(0o700)
        self.folder = self.install_checkpoint(qwen4.MODEL)
        self.marker = self.folder / "provenance.json"
        self.enterContext(
            patch.dict(
                os.environ, {"JARVIS_QWEN4_HOME": str(self.root), "JARVIS_HOME": str(self.root)}
            )
        )
        self.enterContext(
            patch.object(qwen4, "memory_snapshot", return_value={"available_gib": 24})
        )
        self.enterContext(patch.object(qwen4, "gpu_snapshot", return_value={"state": "observed"}))
        self.client = OllamaClient("http://127.0.0.1:1", timeout=4)

    def install_checkpoint(self, model):
        checkpoint = qwen4.CHECKPOINTS[model]
        folder = self.root / "models" / checkpoint.folder
        folder.mkdir(parents=True)
        files = []
        for i, (size, checksum) in enumerate(checkpoint.shards, 1):
            path = folder / f"{checkpoint.stem}-{i:05d}-of-00002.gguf"
            # Sparse fixture records the published size without materializing model data.
            with path.open("wb") as handle:
                handle.truncate(size)
            files.append(
                {
                    "rfilename": f"{qwen4.QUANT}/{path.name}",
                    "size": size,
                    "lfs": {"sha256": checksum},
                }
            )
        (folder / "provenance.json").write_text(
            json.dumps(
                {
                    "revision": checkpoint.revision,
                    "source": checkpoint.source,
                    "quant": qwen4.QUANT,
                    "verified_files": files,
                }
            )
        )
        return folder

    def test_inventory_requires_two_complete_verified_shards(self):
        with patch.object(self.client, "_request", return_value={"models": [{"name": "existing"}]}):
            self.assertEqual(self.client.models(), ["existing", qwen4.MODEL])
            first = qwen4.assets()[1]
            first.write_bytes(b"partial")
            self.assertEqual(self.client.models(), ["existing"])
            self.marker.write_text("{")
            self.assertIsNone(qwen4.assets())

    def test_abliterated_checkpoint_has_its_own_inventory_route_and_runner(self):
        stock, variant = qwen4.MODEL, qwen4.ABLITERATED_MODEL
        with patch.object(self.client, "_request", return_value={"models": [{"name": variant}]}):
            self.assertEqual(self.client.models(), [stock])
            folder = self.install_checkpoint(variant)
            self.assertEqual(self.client.models(), [stock, variant])
        opts = {
            "prompt": "Hello",
            "installed": [stock, variant],
            "default": stock,
            "policy": "qwen4_abliterated",
        }
        self.assertEqual(ModelRouter().choose(**opts, memory_gib=24).model, variant)
        self.assertEqual(ModelRouter().choose(**opts, override=stock, memory_gib=24).model, stock)
        with self.assertRaisesRegex(ValueError, "available RAM"):
            ModelRouter().choose(**opts, memory_gib=19)
        self.assertEqual(
            self.client.chat(variant, [{"role": "user", "content": "Which site?"}])["content"],
            "Cedar",
        )
        launch = json.loads((folder / "launch.json").read_text())["args"]
        self.assertEqual(launch[launch.index("--alias") + 1], variant)
        self.assertEqual(json.loads((folder / "incoming.json").read_text())["model"], variant)
        self.assertFalse((self.folder / "launch.json").exists())

    def test_manual_floor_and_auto_route(self):
        opts = {
            "prompt": "Review this software",
            "installed": [qwen4.MODEL, "qwen3.5:4b"],
            "default": "qwen3.5:4b",
        }
        with self.assertRaisesRegex(ValueError, "available RAM"):
            ModelRouter().choose(**opts, override="jarvis-qwen4", memory_gib=qwen4.MIN_RAM_GIB - 1)
        self.assertEqual(
            ModelRouter().choose(**opts, override="jarvis-qwen4", memory_gib=24).model, qwen4.MODEL
        )
        self.assertEqual(ModelRouter().choose(**opts, memory_gib=24).model, "qwen3.5:4b")

    def test_qwen_policy_prefers_native_model_and_preserves_explicit_override(self):
        opts = {
            "prompt": "Hello",
            "installed": [qwen4.MODEL, "qwen3.5:4b"],
            "default": "qwen3.5:4b",
            "policy": "qwen4",
        }
        self.assertEqual(ModelRouter().choose(**opts, memory_gib=24).model, qwen4.MODEL)
        with self.assertRaisesRegex(ValueError, "available RAM"):
            ModelRouter().choose(**opts, memory_gib=19)
        manual = ModelRouter().choose(**opts, override="qwen3.5:4b", memory_gib=19)
        self.assertEqual(manual.model, "qwen3.5:4b")
        with self.assertRaisesRegex(ValueError, "installation"):
            ModelRouter().choose(**{**opts, "installed": ["qwen3.5:4b"]}, memory_gib=24)

    def test_persisted_qwen_policy_routes_without_ollama_inventory(self):
        settings = Settings(
            self.root / "data",
            self.root / "workspace",
            self.root / "data/jarvis.sqlite3",
            "http://127.0.0.1:1",
            "qwen3.5:4b",
            "test",
            2,
            20,
        )
        agent = JarvisAgent.create(settings)
        save_policy(agent.database, "qwen4")
        with (
            patch.object(agent, "_context", return_value=("Synthetic", [])),
            patch("jarvis.routing.available_memory_gib", return_value=24),
            patch.object(
                agent.ollama,
                "chat_stream",
                return_value=iter([{"message": {"content": "Native answer"}, "done": True}]),
            ) as provider,
        ):
            answer = agent.ask("Analyze this fixture.", agent.new_conversation(), lambda *_: False)
        self.assertEqual(answer, "Native answer")
        self.assertEqual(provider.call_args.args[0], qwen4.MODEL)

    def test_chat_uses_private_socket_and_reaps_runner(self):
        messages = [
            {"role": "system", "content": "Use [K1] Cedar"},
            {"role": "user", "content": "Which site?"},
        ]
        self.client.context_tokens = 16384
        self.client.response_tokens = 4096
        schemas = [
            {
                "type": "function",
                "function": {
                    "name": "current_time",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ]
        chunks = list(self.client.chat_stream(qwen4.MODEL, messages, schemas))
        self.assertEqual(chunks[0]["message"]["content"], "Cedar")
        self.assertIs(chunks[-1]["done"], True)
        captured = json.loads((self.folder / "incoming.json").read_text())
        self.assertEqual(captured["messages"], messages)
        self.assertEqual(captured["max_tokens"], 4096)
        self.assertEqual(captured["tools"], schemas)
        self.assertIs(captured["timings_per_token"], True)
        self.assertNotIn("tool_choice", captured)
        self.assertNotIn("api_key", captured)
        self.assert_cleanup()
        launch = json.loads((self.folder / "launch.json").read_text())
        self.assertEqual(launch["args"][launch["args"].index("-c") + 1], "16384")
        self.assertIn("--no-warmup", launch["args"])
        self.assertEqual(launch["args"][launch["args"].index("-b") + 1], "256")
        self.assertEqual(launch["args"][launch["args"].index("-ub") + 1], "128")

    def test_quick_phone_reply_keeps_low_and_does_not_change_following_turns(self):
        messages = [{"role": "user", "content": "Hello."}]
        incoming = self.folder / "incoming.json"
        with self.client.qwen_turn(threading.Event()) as turn:
            previous = turn.response_tokens
            list(turn.chat_stream(messages, short_voice=True, reason="low"))
            low = json.loads(incoming.read_text())
            self.assertEqual(low["reasoning_budget_tokens"], 64)
            self.assertEqual(low["max_tokens"], min(previous, 8192))
            self.assertEqual(low["temperature"], 0)
            self.assertEqual(turn.response_tokens, previous)
            list(turn.chat_stream(messages, short_voice=True, reason="high"))
            high = json.loads(incoming.read_text())
            self.assertEqual(high["reasoning_budget_tokens"], 1024)
            self.assertEqual(high["max_tokens"], previous)
            list(turn.chat_stream(messages, reason="low"))
            normal = json.loads(incoming.read_text())
            self.assertEqual(normal["reasoning_budget_tokens"], 320)
            self.assertNotIn("temperature", normal)

    def test_agent_sampling_is_per_call(self):
        messages = [{"role": "user", "content": "Synthetic task"}]
        with self.client.qwen_turn(threading.Event()) as turn:
            list(turn.chat_stream(messages, greedy=True))
            incoming = self.folder / "incoming.json"
            self.assertEqual(json.loads(incoming.read_text())["temperature"], 0)
            list(self.client.chat_stream(qwen4.MODEL, messages, native_turn=turn, greedy=True))
            continuation = json.loads(incoming.read_text())
            self.assertEqual(continuation["temperature"], 0)
            self.assertEqual(continuation["reasoning_effort"], "low")
            self.assertEqual(continuation["reasoning_budget_tokens"], 320)
            list(turn.chat_stream(messages, greedy=True, reason=True))
            self.assertEqual(json.loads(incoming.read_text())["reasoning_effort"], "low")
            list(turn.chat_stream(messages))
            default = json.loads(incoming.read_text())
            self.assertNotIn("temperature", default)
            self.assertEqual(default["reasoning_effort"], "low")
            self.assertNotIn("chat_template_kwargs", default)

    def test_reasoning_switches_on_the_same_runner_without_changing_reply_limit(self):
        messages = [{"role": "user", "content": "Synthetic task"}]
        with self.client.qwen_turn(threading.Event()) as turn:
            for setting, reason, expected in (
                ("low", None, "low"),
                ("high", False, "high"),
                ("high", True, "high"),
                ("low", "high", "high"),
                ("high", "low", "low"),
                ("high", "direct", None),
                ("low", False, "low"),
            ):
                with self.subTest(setting=setting, reason=reason):
                    reasoning.save_effort(self.root, setting)
                    list(turn.chat_stream(messages, reason=reason))
                    request = json.loads((self.folder / "incoming.json").read_text())
                    self.assertEqual(request["max_tokens"], 2048)
                    self.assertEqual(turn.last_reply_limit, 2048)
                    self.assertEqual(request.get("reasoning_effort"), expected)
                    if expected:
                        self.assertNotIn("chat_template_kwargs", request)
                        self.assertEqual(
                            request["reasoning_budget_tokens"], 1024 if expected == "high" else 320
                        )
                    else:
                        self.assertFalse(request["chat_template_kwargs"]["enable_thinking"])
                        self.assertNotIn("reasoning_budget_tokens", request)
            self.assertEqual(
                len(set((self.folder / "request-launches.txt").read_text().splitlines())), 1
            )
        self.assert_cleanup()

    def test_agent_reply_fits_each_prompt_without_reloading_or_changing_budget(self):
        large = [{"role": "system", "content": "x" * 9000}]
        task = [{"role": "user", "content": "Synthetic task"}]
        incoming = self.folder / "incoming.json"
        with (
            self.client.qwen_turn(threading.Event()) as turn,
            patch.object(turn, "_prompt_tokens", side_effect=[7200, 7000, 100]) as count,
        ):
            self.assertFalse(turn.fit_reply)
            turn.fit_reply = True
            self.assertTrue(list(turn.chat_stream(large + task))[-1]["done"])
            address = turn.address
            request = json.loads(incoming.read_text())
            self.assertEqual(request["messages"], large + task)
            self.assertEqual(request["max_tokens"], 992)
            self.assertEqual(turn.last_reply_limit, 992)
            self.assertEqual(turn.window, 8192)
            with self.assertRaises(qwen4.ResponseLimit):
                list(turn.chat_stream(large + [{"role": "user", "content": "Limited fixture"}]))
            self.assertEqual(turn.last_reply_limit, 1192)
            self.assertEqual(json.loads(incoming.read_text())["max_tokens"], 1192)
            self.assertEqual(turn.response_tokens, 2048)
            list(turn.chat_stream(large + task))
            self.assertEqual(turn.last_reply_limit, 2048)
            self.assertEqual(json.loads(incoming.read_text())["max_tokens"], 2048)
            turn.response_tokens = 32
            list(turn.chat_stream(task))
            self.assertEqual(turn.last_reply_limit, 32)
            self.assertEqual(count.call_count, 3)
            self.assertEqual(address, turn.address)
        self.assert_cleanup()

    def test_agent_tight_fit_recounts_direct_template_before_generation(self):
        messages = [{"role": "user", "content": "x" * 8500}]
        with (
            self.client.qwen_turn(threading.Event()) as turn,
            patch.object(turn, "_prompt_tokens", side_effect=[8130, 8140]) as count,
        ):
            turn.fit_reply = True
            list(turn.chat_stream(messages, reason=True))
            first, second = (json.loads(call.args[0]) for call in count.call_args_list)
            self.assertEqual(first["reasoning_effort"], "low")
            self.assertFalse(second["chat_template_kwargs"]["enable_thinking"])
            self.assertNotIn("reasoning_effort", second)
            self.assertNotIn("reasoning_budget_tokens", second)
            sent = json.loads((self.folder / "incoming.json").read_text())
            self.assertEqual(sent, {**second, "max_tokens": 52})
            self.assertEqual(turn.last_reply_limit, 52)
        self.assert_cleanup()

    def test_agent_refuses_unverified_or_full_prompt_and_resets_previous_limit(self):
        with self.client.qwen_turn(threading.Event()) as turn:
            turn.fit_reply = True
            list(turn.chat_stream([{"role": "user", "content": "Short"}]))
            self.assertEqual(turn.last_reply_limit, 2048)
            for count in (None, 8192, 9100):
                with (
                    self.subTest(count=count),
                    patch.object(turn, "_prompt_tokens", return_value=count),
                    self.assertRaisesRegex(StreamError, "Shorten the input"),
                ):
                    list(turn.chat_stream([{"role": "user", "content": "x" * 9500}]))
                self.assertEqual(turn.last_reply_limit, 0)
            with (
                patch.object(turn, "_prompt_tokens", side_effect=[8130, None]),
                self.assertRaisesRegex(StreamError, "verify the prompt size"),
            ):
                list(turn.chat_stream([{"role": "user", "content": "x" * 9500}], reason=True))
            self.assertEqual(
                len((self.folder / "request-launches.txt").read_text().splitlines()), 1
            )
        self.assert_cleanup()

    def test_large_chat_reply_starts_at_131k_without_a_second_launch(self):
        self.client.context_tokens = qwen4.MAX_CONTEXT
        self.client.response_tokens = 65536
        with (
            patch.object(qwen4, "free_vram_mib", return_value=5700),
            patch.object(qwen4, "memory_snapshot", return_value={"available_gib": 39}),
            patch.object(qwen4, "gpu_snapshot", return_value={"state": "observed"}) as observe,
            self.client.qwen_turn(threading.Event()) as turn,
            patch.object(turn, "_prompt_tokens", side_effect=AssertionError("unneeded count")),
        ):
            for tools in (None, [tool.schema() for tool in TOOL_DEFINITIONS]):
                list(turn.chat_stream([{"role": "user", "content": "Hi"}], tools))
                self.assertEqual(turn.window, 131072)
                self.assertEqual(turn.last_reply_limit, 65536)
                request = json.loads((self.folder / "incoming.json").read_text())
                self.assertEqual(request["max_tokens"], 65536)
                self.assertEqual(request.get("tools"), tools)
            observe.assert_called_once()
        self.assert_cleanup()

    def test_large_chat_fits_only_output_to_preload_capacity_and_recounts_each_round(self):
        self.client.context_tokens = 131072
        self.client.response_tokens = 65536
        schemas = [tool.schema() for tool in TOOL_DEFINITIONS]
        with (
            self.client.qwen_turn(threading.Event()) as turn,
            patch.object(turn, "_prompt_tokens", side_effect=[2048, 3072]) as count,
        ):
            turn._grow(131072, time.monotonic() + 4)
            self.assertEqual(turn.window, 32768)
            address = turn.address
            for suffix, expected in (("", 30720), (" again", 29696)):
                messages = [{"role": "user", "content": "Save the cedar fixture" + suffix}]
                result = list(turn.chat_stream(messages, schemas))
                self.assertEqual(
                    result[-1]["message"]["tool_calls"][0]["function"]["name"], "write_file"
                )
                measured = json.loads(count.call_args.args[0])
                request = json.loads((self.folder / "incoming.json").read_text())
                self.assertEqual(measured["tools"], schemas)
                self.assertEqual(measured["messages"], messages)
                self.assertEqual(request, {**measured, "max_tokens": expected})
                self.assertEqual(turn.last_reply_limit, expected)
                self.assertEqual(turn.response_tokens, 65536)
                self.assertEqual(turn.address, address)
        self.assert_cleanup()

    def test_near_max_reply_skips_a_probe_that_cannot_fit_the_chat_template(self):
        self.client.context_tokens = qwen4.MAX_CONTEXT
        self.client.response_tokens = 65535
        with (
            patch.object(qwen4, "free_vram_mib", return_value=5700),
            patch.object(qwen4, "memory_snapshot", return_value={"available_gib": 39}),
            patch.object(qwen4, "gpu_snapshot", return_value={"state": "observed"}) as observe,
            self.client.qwen_turn(threading.Event()) as turn,
            patch.object(turn, "_prompt_tokens", return_value=48),
        ):
            list(turn.chat_stream([{"role": "user", "content": "Hi"}]))
            self.assertEqual(turn.window, 131072)
            self.assertEqual(turn.last_reply_limit, 65535)
            observe.assert_called_once()
        self.assert_cleanup()

    def test_large_chat_never_sends_unverified_or_full_tool_prompt(self):
        self.client.context_tokens = 131072
        self.client.response_tokens = 65536
        with self.client.qwen_turn(threading.Event()) as turn:
            for count in (None, 32768, 40000):
                with (
                    self.subTest(count=count),
                    patch.object(turn, "_prompt_tokens", return_value=count),
                    self.assertRaisesRegex(StreamError, "Shorten the input") as error,
                ):
                    list(
                        turn.chat_stream(
                            [{"role": "user", "content": "Save the cedar fixture"}],
                            [tool.schema() for tool in TOOL_DEFINITIONS],
                            required_tool="write_file",
                        )
                    )
                if count:
                    self.assertIsInstance(error.exception, qwen4.ContextLimit)
                self.assertEqual(turn.last_reply_limit, 0)
                self.assertFalse((self.folder / "incoming.json").exists())
        self.assert_cleanup()

    def test_autofit_leaves_regular_chat_and_tool_agent_limits_unchanged(self):
        self.client.context_tokens = 131072
        for reply, agent in ((32768, False), (65536, True)):
            self.client.response_tokens = reply
            with (
                self.subTest(reply=reply, agent=agent),
                self.client.qwen_turn(threading.Event()) as turn,
                self.assertRaisesRegex(StreamError, "GPU memory"),
            ):
                turn.fit_reply = agent
                list(
                    turn.chat_stream(
                        [{"role": "user", "content": "Hi"}],
                        [tool.schema() for tool in TOOL_DEFINITIONS],
                    )
                )
        self.assertFalse((self.folder / "incoming.json").exists())

    def test_long_window_fits_only_opted_in_text_and_still_checks_memory(self):
        messages = [{"role": "user", "content": "x" * 70000}]
        schemas = [tool.schema() for tool in TOOL_DEFINITIONS]
        self.client.context_tokens = 65536
        with (
            self.client.qwen_turn(threading.Event()) as turn,
            patch.object(turn, "_prompt_tokens", return_value=64536),
        ):
            list(turn.chat_stream([{"role": "user", "content": "Warm"}]))
            address = turn.address
            for fit, tools in ((False, None), (True, schemas)):
                turn.fit_reply = fit
                with (
                    self.subTest(fit=fit),
                    self.assertRaisesRegex(StreamError, "Shorten the input"),
                ):
                    list(turn.chat_stream(messages, tools))
                self.assertEqual(turn.address, address)
            with self.assertRaisesRegex(StreamError, "GPU memory"):
                list(turn.chat_stream(messages))
            self.assertEqual(turn.last_reply_limit, 0)
        self.assert_cleanup()

    def test_agent_long_prompt_reuses_resident_window_and_fits_configured_ceiling(self):
        self.client.context_tokens = 65536
        self.client.response_tokens = 32768
        gpu = {
            "state": "observed",
            "devices": [{"total_vram_bytes": 6144 * 2**20, "used_vram_bytes": 500 * 2**20}],
        }
        with (
            patch.object(qwen4, "gpu_snapshot", return_value=gpu),
            patch.object(qwen4, "memory_snapshot", return_value={"available_gib": 39}),
            self.client.qwen_turn(threading.Event()) as turn,
            patch.object(turn, "_prompt_tokens", return_value=35000) as count,
        ):
            turn.fit_reply = True
            list(turn.chat_stream([{"role": "user", "content": "Warm"}]))
            address = turn.address
            self.assertEqual(turn.window, 65536)
            self.assertEqual(turn.last_reply_limit, 32768)
            list(turn.chat_stream([{"role": "user", "content": "x" * 70100}], reason=True))
            count.assert_called_once()
            self.assertEqual(turn.address, address)
            self.assertEqual(turn.last_reply_limit, 30536)
            self.assertEqual(turn.response_tokens, 32768)
            request = json.loads((self.folder / "incoming.json").read_text())
            self.assertEqual(request["max_tokens"], 30536)
            self.assertEqual(request["reasoning_effort"], "low")
        self.assert_cleanup()

    def test_agent_large_reply_respects_hardware_capacity_and_reuses_warm_slot(self):
        self.client.context_tokens = 131072
        self.client.response_tokens = 32768
        messages = [{"role": "user", "content": "Small task"}]
        for gpu, capacity in (
            ({"state": "observed"}, 32768),
            ({"state": "unavailable"}, 16384),
        ):
            with (
                self.subTest(capacity=capacity),
                patch.object(qwen4, "CPU_SCOPE", []),
                patch.object(qwen4, "gpu_snapshot", return_value=gpu) as observe,
                self.client.qwen_turn(threading.Event()) as turn,
                patch.object(turn, "_prompt_tokens", return_value=95),
            ):
                turn.fit_reply = True
                for _ in range(2):
                    self.assertTrue(list(turn.chat_stream(messages))[-1]["done"])
                    self.assertEqual(turn.window, capacity)
                    self.assertEqual(turn.last_reply_limit, capacity - 95)
                    self.assertEqual(turn.context, 131072)
                    self.assertEqual(turn.response_tokens, 32768)
                observe.assert_called_once()
                sent = json.loads((self.folder / "incoming.json").read_text())
                self.assertEqual(sent["max_tokens"], capacity - 95)
            self.assert_cleanup()

    def test_agent_growth_after_planning_fits_low_memory_and_keeps_minimum_ram_guard(self):
        self.client.context_tokens = 131072
        messages = [{"role": "user", "content": "Small task"}]
        with (
            self.client.qwen_turn(threading.Event()) as turn,
            patch.object(turn, "_prompt_tokens", return_value=95),
        ):
            turn.fit_reply = True
            turn.response_tokens = 32
            list(turn.chat_stream(messages))
            self.assertEqual(turn.window, 16384)
            turn.response_tokens = 32768
            list(turn.chat_stream(messages))
            self.assertEqual(turn.window, 32768)
            self.assertEqual(turn.last_reply_limit, 32768 - 95)
        self.assert_cleanup()
        self.client.response_tokens = 32768
        with (
            self.client.qwen_turn(threading.Event()) as turn,
            patch.object(qwen4, "memory_snapshot", return_value={"available_gib": 19}),
            patch.object(qwen4.subprocess, "Popen") as launch,
            self.assertRaisesRegex(StreamError, "20 GiB"),
        ):
            turn.fit_reply = True
            list(turn.chat_stream(messages))
        launch.assert_not_called()

    def test_adaptive_growth_rechecks_fit_when_available_vram_drops(self):
        self.client.context_tokens = 131072
        roomy = {
            "state": "observed",
            "devices": [{"total_vram_bytes": 6144 * 2**20, "used_vram_bytes": 500 * 2**20}],
        }
        limited = {
            "state": "observed",
            "devices": [{"total_vram_bytes": 6144 * 2**20, "used_vram_bytes": 2000 * 2**20}],
        }
        for counts, expected, reason in (
            ([95], 32673, False),
            ([None, 95], 32673, False),
            ([32500], 268, True),
            ([32707, 32713], 55, True),
            ([32768, 32768], None, False),
            ([None, None], None, False),
        ):
            with (
                self.subTest(counts=counts),
                patch.object(qwen4, "gpu_snapshot", side_effect=[roomy, limited]),
                patch.object(qwen4, "memory_snapshot", return_value={"available_gib": 40}),
                self.client.qwen_turn(threading.Event()) as turn,
                patch.object(turn, "_prompt_tokens", side_effect=counts),
            ):
                turn.fit_reply = True
                turn.response_tokens = 32
                list(turn.chat_stream([{"role": "user", "content": "Plan"}]))
                self.assertEqual(turn.window, 16384)
                before = (self.folder / "incoming.json").read_bytes()
                turn.response_tokens = 32768
                task = [{"role": "user", "content": "x" * 45000}]
                if expected is None:
                    with self.assertRaisesRegex(StreamError, "Shorten the input"):
                        list(turn.chat_stream(task))
                    self.assertEqual((self.folder / "incoming.json").read_bytes(), before)
                    self.assertEqual(turn.last_reply_limit, 0)
                else:
                    list(turn.chat_stream(task, reason=reason))
                    request = json.loads((self.folder / "incoming.json").read_text())
                    self.assertEqual(request["messages"], task)
                    self.assertEqual(request["max_tokens"], expected)
                    self.assertEqual(turn.last_reply_limit, expected)
                    if expected < 64:
                        self.assertNotIn("reasoning_effort", request)
                        self.assertNotIn("reasoning_budget_tokens", request)
                    else:
                        self.assertEqual(request["reasoning_effort"], "low")
                        self.assertEqual(
                            request["reasoning_budget_tokens"], min(320, expected // 2)
                        )
                self.assertEqual(turn.window, 32768)
                self.assertEqual(turn.response_tokens, 32768)
            self.assert_cleanup()

    def test_required_native_tool_limits_schemas_and_checks_selected_name(self):
        schemas = [tool.schema() for tool in TOOL_DEFINITIONS]
        messages = [{"role": "user", "content": "Save the cedar fixture"}]
        with self.client.qwen_turn(threading.Event()) as turn:
            result = list(turn.chat_stream(messages, schemas, required_tool="write_file"))
            self.assertEqual(
                result[-1]["message"]["tool_calls"][0]["function"]["name"], "write_file"
            )
            request = json.loads((self.folder / "incoming.json").read_text())
            self.assertFalse(request["chat_template_kwargs"]["enable_thinking"])
            self.assertNotIn("reasoning_effort", request)
            self.assertNotIn("reasoning_budget_tokens", request)
            self.assertEqual(
                request["tools"], [s for s in schemas if s["function"]["name"] == "write_file"]
            )
            self.assertEqual(schemas, [tool.schema() for tool in TOOL_DEFINITIONS])
            self.assertIn("Call only write_file", request["messages"][0]["content"])
            self.assertEqual(request["messages"][1:], messages)
            prior = [{"role": "system", "content": "Keep instructions"}, *messages]
            list(turn.chat_stream(prior, schemas, required_tool="write_file"))
            request = json.loads((self.folder / "incoming.json").read_text())
            self.assertTrue(request["messages"][0]["content"].startswith("Keep instructions\n"))
            self.assertEqual(prior[0]["content"], "Keep instructions")
            self.assertEqual(
                request["tool_choice"], {"type": "function", "function": {"name": "write_file"}}
            )
            with self.assertRaisesRegex(StreamError, "outside the active tool policy"):
                list(turn.chat_stream(messages, schemas, required_tool="current_time"))

    def assert_cleanup(self):
        launch = json.loads((self.folder / "launch.json").read_text())
        self.assertFalse(Path(launch["address"]).parent.exists())
        self.assertFalse((Path("/proc") / str(launch["pid"])).exists())
        self.assertIn("--no-agent", launch["args"])
        self.assertIn("--offline", launch["args"])
        self.assertIn("--cache-prompt", launch["args"])
        self.assertEqual(launch["args"][launch["args"].index("--cache-ram") + 1], "0")

    def test_long_context_grows_once_and_releases_the_old_runner(self):
        self.client.context_tokens = 131072
        gpu = {
            "state": "observed",
            "devices": [{"total_vram_bytes": 6144 * 2**20, "used_vram_bytes": 500 * 2**20}],
        }
        with (
            patch.object(qwen4, "gpu_snapshot", return_value=gpu),
            patch.object(qwen4, "memory_snapshot", return_value={"available_gib": 39}),
            self.client.qwen_turn(threading.Event()) as turn,
        ):

            def ask(text):
                return list(turn.chat_stream([{"role": "user", "content": text}]))

            ask("Hi")
            first = turn.address
            self.assertEqual(turn.window, 16384)
            ask("x" * 70000)
            self.assertFalse(first.exists())
            self.assertEqual(turn.window, 131072)
            second = turn.address
            args = json.loads((self.folder / "launch.json").read_text())["args"]
            self.assertEqual(args[args.index("-c") + 1], "131072")
            self.assertEqual(args[args.index("--cache-type-k") + 1], "q8_0")
            self.assertEqual(args[args.index("--cache-type-v") + 1], "q8_0")
            self.assertNotIn("draft-mtp", args)
            ask("Short follow-up")
            self.assertEqual(second, turn.address)
        self.assert_cleanup()

    def test_long_context_respects_real_headroom(self):
        self.client.context_tokens = 131072
        for free, ram, error in [(4999, 39, "GPU memory"), (5200, 29, "30 GiB")]:
            gpu = {
                "state": "observed",
                "devices": [
                    {"total_vram_bytes": 6144 * 2**20, "used_vram_bytes": (6144 - free) * 2**20}
                ],
            }
            memory = {"available_gib": ram}
            self.assertEqual(qwen4.context_capacity(memory, gpu), 32768)
            with (
                self.subTest(free=free, ram=ram),
                patch.object(qwen4, "gpu_snapshot", return_value=gpu),
                patch.object(qwen4, "memory_snapshot", return_value=memory),
                patch.object(qwen4.subprocess, "Popen") as launch,
                self.assertRaisesRegex(StreamError, error),
            ):
                self.client.chat(qwen4.MODEL, [{"role": "user", "content": "x" * 70000}])
            launch.assert_not_called()
        self.assertEqual(qwen4.context_capacity({}, {"state": "unavailable"}), 16384)

    def test_context_ceiling_is_explicit_before_launch(self):
        self.client.context_tokens = qwen4.MAX_CONTEXT + 1
        with (
            self.assertRaisesRegex(StreamError, "1,048,576.*Settings"),
            patch.object(qwen4.subprocess, "Popen") as launch,
        ):
            self.client.chat(qwen4.MODEL, [])
        launch.assert_not_called()

    def test_cpu_fallback_has_an_independent_context_ceiling(self):
        self.client.context_tokens = qwen4.CPU_MAX_CONTEXT + 1
        with (
            patch.object(qwen4, "gpu_snapshot", return_value={"state": "unavailable"}),
            self.assertRaisesRegex(StreamError, "NVIDIA is unavailable.*16,384"),
            patch.object(qwen4.subprocess, "Popen") as launch,
        ):
            self.client.chat(qwen4.MODEL, [])
        launch.assert_not_called()

    def test_speculative_decoding_respects_gpu_headroom_and_context(self):
        for context, used_mib, expected in (
            (16384, 32, True),
            (16384, 1024, False),
            (32768, 32, False),
        ):
            with (
                self.subTest(context=context, used_mib=used_mib),
                patch.object(
                    qwen4,
                    "gpu_snapshot",
                    return_value={
                        "state": "observed",
                        "devices": [
                            {"total_vram_bytes": 6141 * 2**20, "used_vram_bytes": used_mib * 2**20}
                        ],
                    },
                ),
            ):
                self.client.context_tokens = context
                self.client.chat(qwen4.MODEL, [{"role": "user", "content": "Which site?"}])
                args = json.loads((self.folder / "launch.json").read_text())["args"]
                self.assertEqual("draft-mtp" in args, expected)
                self.assertEqual(args[args.index("-b") + 1], "512" if expected else "256")
                self.assertEqual(args[args.index("-ub") + 1], "256" if expected else "128")

    def test_expert_cache_is_optional_and_preserves_desktop_headroom(self):
        card = {
            "name": "NVIDIA GeForce RTX 4050 Laptop GPU",
            "total_vram_bytes": 6141 * 2**20,
            "used_vram_bytes": 40 * 2**20,
        }
        gpu = {"state": "observed", "devices": [card]}
        for setting, used, ram, expected in (
            ("", 40, 40, 0),
            ("invalid", 40, 40, 0),
            ("4096", 40, 40, 0),
            ("1024", 40, 40, 1024),
            ("1024", 120, 40, 768),
            ("768", 40, 40, 768),
            ("1024", 330, 40, 0),
            ("1024", 40, 31, 0),
        ):
            with (
                self.subTest(setting=setting, used=used, ram=ram),
                patch.dict(os.environ, {"JARVIS_QWEN4_EXPERT_CACHE_MIB": setting}),
            ):
                card["used_vram_bytes"] = used * 2**20
                self.assertEqual(qwen4._expert_cache_mib(gpu, {"available_gib": ram}), expected)
        with patch.dict(os.environ, {"JARVIS_QWEN4_EXPERT_CACHE_MIB": "1024"}):
            card["name"] = None
            self.assertEqual(qwen4._expert_cache_mib(gpu, {"available_gib": 40}), 0)
            card["name"] = "Other device"
            self.assertEqual(qwen4._expert_cache_mib(gpu, {"available_gib": 40}), 0)
            self.assertEqual(qwen4._expert_cache_mib({}, {"available_gib": 40}), 0)

    def test_expert_cache_targets_only_the_tuned_mtp_slot(self):
        for context, model, mtp, cpu, expected in (
            (65536, qwen4.ABLITERATED_MODEL, True, False, True),
            (65536, qwen4.MODEL, True, False, False),
            (65536, qwen4.ABLITERATED_MODEL, False, False, False),
            (16384, qwen4.ABLITERATED_MODEL, True, False, False),
            (131072, qwen4.ABLITERATED_MODEL, False, False, False),
            (16384, qwen4.ABLITERATED_MODEL, False, True, False),
        ):
            args = qwen4.server_args(
                self.runner,
                self.folder,
                self.root / "chat.sock",
                context,
                mtp=mtp,
                cpu=cpu,
                alias=model,
                expert_cache_mib=1024,
            )
            for flag in ("--moe-cache-mib", "--cpu-moe", "--moe-cache-cpu-share"):
                self.assertEqual(flag in args, expected)
            self.assertEqual(args[args.index("--fit") + 1], "off" if cpu or expected else "on")
            if expected:
                for flag in ("-t", "--threads-batch"):
                    self.assertEqual(args[args.index(flag) + 1], str(min(os.cpu_count() or 8, 12)))
                self.assertEqual(args[args.index("--moe-cache-mib") + 1], "1024")
                self.assertEqual(args[args.index("--moe-cache-cpu-share") + 1], "1.0")
                self.assertEqual(args[args.index("--gpu-layers") + 1], "all")

    def test_resident_experts_require_ac_and_memory_and_keep_embeddings_lazy(self):
        for choice, cache, total, free, ac, expected in (
            ("1", 1024, 46, 39, True, True),
            ("", 1024, 46, 39, True, False),
            ("1", 1024, 46, 39, False, False),
            ("1", 1024, 46, 37, True, False),
            ("1", 1024, 42, 40, True, False),
            ("1", 768, 46, 40, True, False),
            ("1", 0, 46, 40, True, False),
        ):
            with (
                self.subTest(choice=choice, cache=cache, total=total, free=free, ac=ac),
                patch.dict(os.environ, {"JARVIS_QWEN4_RESIDENT_EXPERTS": choice}),
                patch.object(qwen4.warm_runner, "on_ac", return_value=ac),
            ):
                enabled = qwen4._resident_experts(
                    cache, {"total_gib": total, "available_gib": free}
                )
                self.assertIs(enabled, expected)
                args = qwen4.server_args(
                    self.runner,
                    self.folder,
                    self.root / "chat.sock",
                    65536,
                    mtp=True,
                    alias=qwen4.ABLITERATED_MODEL,
                    expert_cache_mib=cache,
                    resident_experts=enabled,
                )
                self.assertEqual(
                    args[args.index("--load-mode") + 1], "none" if expected else "mmap"
                )
                self.assertEqual(args[args.index("--lazy-mode") + 1], "on")

    def test_expert_cache_startup_failure_retries_once_before_submission(self):
        model = qwen4.ABLITERATED_MODEL
        folder = self.install_checkpoint(model)
        card = {
            "name": "RTX 4050 Laptop GPU",
            "total_vram_bytes": 6141 * 2**20,
            "used_vram_bytes": 40 * 2**20,
        }
        args_seen = []
        real = qwen4.server_args

        def capture(*args, **kwargs):
            cmd = real(*args, **kwargs)
            args_seen.append(cmd)
            if "--moe-cache-mib" in cmd:
                return ["/bin/false"]
            return cmd

        with (
            patch.dict(os.environ, {"JARVIS_QWEN4_EXPERT_CACHE_MIB": "1024"}),
            patch.object(
                qwen4, "gpu_snapshot", return_value={"state": "observed", "devices": [card]}
            ),
            patch.object(qwen4, "memory_snapshot", return_value={"available_gib": 40}),
            patch.object(qwen4, "server_args", side_effect=capture),
            qwen4.ModelTurn(
                threading.Event(), context=65536, response_tokens=8192, timeout=5, model=model
            ) as turn,
        ):
            turn._grow(65536, time.monotonic() + 5)
            self.assertEqual(len(args_seen), 2)
            self.assertIn("--moe-cache-mib", args_seen[0])
            self.assertNotIn("--moe-cache-mib", args_seen[1])
            self.assertTrue((folder / "launch.json").is_file())
            self.assertFalse((folder / "incoming.json").exists())

    def test_draft_depth_and_threads_are_specific_to_the_measured_profile(self):
        sc117 = qwen4.ABLITERATED_MODEL
        for model, context, mtp, cpu, depth, threads in (
            (sc117, 65536, True, False, "2", "8"),
            (sc117, 65536, False, False, None, "12"),
            (sc117, 16384, True, False, "1", "12"),
            (qwen4.MODEL, 65536, True, False, "1", "12"),
            (sc117, 131072, False, False, None, "12"),
            (sc117, 16384, False, True, None, "4"),
        ):
            with (
                self.subTest(alias=model, context=context, mtp=mtp, cpu=cpu),
                patch.object(qwen4.os, "cpu_count", return_value=16),
            ):
                args = qwen4.server_args(
                    self.runner,
                    self.folder,
                    self.root / "chat.sock",
                    context,
                    cpu=cpu,
                    mtp=mtp,
                    alias=model,
                )
                self.assertEqual(args[args.index("--threads-batch") + 1], threads)
                if depth:
                    self.assertEqual(args[args.index("--spec-draft-n-max") + 1], depth)
                else:
                    self.assertNotIn("--spec-draft-n-max", args)
                self.assertEqual(args[args.index("-np") + 1], "1")
                self.assertEqual(args[args.index("--load-mode") + 1], "mmap")

    def test_medium_batch_requires_benchmarked_window_and_spare_ram_and_vram(self):
        self.install_checkpoint(qwen4.ABLITERATED_MODEL)
        for model, window, free, available, expected in [
            (qwen4.ABLITERATED_MODEL, 131072, 5600, 38, 1024),
            (qwen4.ABLITERATED_MODEL, 262144, 5600, 38, 1024),
            (qwen4.ABLITERATED_MODEL, 262144, 5599, 40, 256),
            (qwen4.ABLITERATED_MODEL, 131072, 5600, 37, 256),
            (qwen4.ABLITERATED_MODEL, 524288, 5600, 40, 256),
            (qwen4.ABLITERATED_MODEL, 1048576, 5600, 40, 256),
            (qwen4.MODEL, 131072, 5600, 40, 256),
        ]:
            with (
                self.subTest(model=model, window=window, free=free, available=available),
                patch.object(qwen4, "free_vram_mib", return_value=free),
                patch.object(qwen4, "memory_snapshot", return_value={"available_gib": available}),
                qwen4.ModelTurn(
                    threading.Event(),
                    context=1048576,
                    response_tokens=32768,
                    timeout=4,
                    model=model,
                ) as turn,
            ):
                turn._grow(window, time.monotonic() + 4)
                folder = self.root / "models" / qwen4.CHECKPOINTS[model].folder
                args = json.loads((folder / "launch.json").read_text())["args"]
                self.assertEqual(args[args.index("-b") + 1], str(expected))
                self.assertEqual(args[args.index("-ub") + 1], str(expected // 2))
                self.assertNotIn("draft-mtp", args)
        self.assert_cleanup()

    def test_variant_uses_larger_batches_only_on_the_guarded_gpu_path(self):
        for cpu, mtp, batch in [(False, True, "1024"), (False, False, "256"), (True, False, "128")]:
            with self.subTest(cpu=cpu, mtp=mtp):
                args = qwen4.server_args(
                    self.runner,
                    self.folder,
                    self.root / "chat.sock",
                    cpu=cpu,
                    mtp=mtp,
                    alias=qwen4.ABLITERATED_MODEL,
                )
                self.assertEqual(args[args.index("-b") + 1], batch)
                self.assertEqual(args[args.index("-ub") + 1], str(int(batch) // 2))

    def test_native_round_trip_obeys_approval_and_returns_the_actual_result(self):
        settings = Settings(
            self.root / "db",
            self.root / "workspace",
            self.root / "db/test.db",
            "http://127.0.0.1:1",
            "jarvis-qwen4",
            "test",
            2,
            20,
            import_inbox=self.root / "inbox",
        )
        agent = JarvisAgent.create(settings)
        seen = []
        events = []
        with patch("jarvis.routing.available_memory_gib", return_value=24):
            for violation in ("unknown field", "wrong type"):
                result = agent.ask(
                    f"Save the cedar fixture with {violation}",
                    agent.new_conversation(),
                    lambda *args: seen.append(args) or False,
                    model=qwen4.MODEL,
                    on_event=events.append,
                )
                self.assertEqual(result, "Denied.")
                self.assertFalse((settings.workspace / "cedar.txt").exists())
            self.assertEqual(seen, [])
            for decision, answer in [(False, "Denied."), (True, "Saved.")]:

                def approve(name, arguments):
                    seen.append((name, arguments))
                    return decision

                result = agent.ask(
                    "Save the cedar fixture",
                    agent.new_conversation(),
                    approve,
                    model=qwen4.MODEL,
                    on_event=events.append,
                )
                self.assertEqual(result, answer)
                self.assertEqual((settings.workspace / "cedar.txt").exists(), decision)
        self.assertEqual((settings.workspace / "cedar.txt").read_text(), "Birch")
        self.assertEqual(seen, [("write_file", {"path": "cedar.txt", "content": "Birch"})] * 2)
        self.assertEqual(
            [e["result"]["ok"] for e in events if e["type"] == "tool_result"],
            [False, False, False, True],
        )
        self.assertEqual([t["approved"] for t in agent.database.recent_audit()], [1, 0, 0, 0])
        launches = (self.folder / "request-launches.txt").read_text().splitlines()
        self.assertEqual(len(launches), 8)
        for initial, resumed in zip(launches[::2], launches[1::2], strict=True):
            self.assertEqual(initial, resumed, "Tool continuation must use the same runner")
        self.assertEqual(len(set(launches)), 4, "Each turn must own its own runner")
        self.assert_cleanup()

    def test_qwen_turn_deadline_does_not_include_approval_wait(self):
        self.client.timeout = 1
        cancel = threading.Event()
        user = [{"role": "user", "content": "Question"}]
        with self.client.qwen_turn(cancel) as turn:
            list(self.client.chat_stream(qwen4.MODEL, user, native_turn=turn))
            time.sleep(1.1)
            list(self.client.chat_stream(qwen4.MODEL, user, native_turn=turn))
        launches = (self.folder / "request-launches.txt").read_text().splitlines()
        self.assertEqual(len(launches), 2)
        self.assertEqual(launches[0], launches[1])
        self.assert_cleanup()

    def test_cancel_after_first_round_reaps_turn_runner(self):
        cancel = threading.Event()
        user = [{"role": "user", "content": "Question"}]
        with self.client.qwen_turn(cancel) as turn:
            list(self.client.chat_stream(qwen4.MODEL, user, native_turn=turn))
            cancel.set()
            with self.assertRaises(Cancelled):
                list(self.client.chat_stream(qwen4.MODEL, user, native_turn=turn))
        launches = (self.folder / "request-launches.txt").read_text().splitlines()
        self.assertEqual(len(launches), 1)
        self.assert_cleanup()

    def test_incomplete_ambiguous_or_unregistered_calls_never_escape_reader(self):
        def frame(delta, finish=None):
            return (
                b"data: "
                + json.dumps({"choices": [{"delta": delta, "finish_reason": finish}]}).encode()
                + b"\n"
            )

        def call(name, args):
            return frame(
                {"tool_calls": [{"index": 0, "function": {"name": name, "arguments": args}}]}
            )

        valid = call("read_file", '{"path":"cedar.txt"}')
        finish = frame({}, "tool_calls")
        done = b"data: [DONE]\n"
        for records in (
            valid,
            valid + done,
            valid + finish,
            valid + frame({}, "stop") + done,
            call("unregistered", "{}") + finish + done,
            call("read_file", '{"path":') + finish + done,
            call("read_file", '{"path":"cedar","path":"birch"}') + finish + done,
            call("read_file", '["cedar"]') + finish + done,
            call("read_file", {"path": "cedar.txt"}) + finish + done,
        ):
            with self.subTest(records=records), self.assertRaises(StreamError):
                for chunk in qwen4._read_events(BytesIO(records), {"read_file"}):
                    self.assertNotIn("tool_calls", chunk["message"])

    def test_prior_ollama_tool_history_is_accepted_by_llama_cpp(self):
        call = {"function": {"name": "read_file", "arguments": {"path": "notes.txt"}}}
        messages = [
            {"role": "user", "content": "Read the notes"},
            {"role": "assistant", "content": "", "tool_calls": [call]},
            {"role": "tool", "tool_name": "read_file", "content": "Cedar"},
            {"role": "assistant", "content": "The notes say Cedar."},
            {"role": "user", "content": "What did the notes say?"},
        ]
        self.client.chat(qwen4.MODEL, messages)
        body = json.loads((self.folder / "incoming.json").read_text())
        self.assertNotIn("tools", body)
        adapted = body["messages"][1]["tool_calls"][0]
        self.assertEqual(adapted["type"], "function")
        self.assertEqual(adapted["function"]["name"], "read_file")
        self.assertEqual(json.loads(adapted["function"]["arguments"]), {"path": "notes.txt"})
        self.assertEqual(
            body["messages"][2],
            {
                "role": "tool",
                "name": "read_file",
                "tool_call_id": adapted["id"],
                "content": "Cedar",
            },
        )
        self.assertNotIn("type", messages[1]["tool_calls"][0])
        self.assertIn("tool_name", messages[2])

    def test_tool_ids_stay_with_matching_round_and_call(self):
        def call(path):
            return {"function": {"name": "read_file", "arguments": {"path": path}}}

        messages = [
            {"role": "assistant", "content": "", "tool_calls": [call("a"), call("b")]},
            {"role": "tool", "tool_name": "read_file", "content": "first"},
            {"role": "tool", "tool_name": "read_file", "content": "second"},
            {"role": "user", "content": "read c"},
            {"role": "assistant", "content": "", "tool_calls": [call("c")]},
            {"role": "tool", "tool_name": "read_file", "content": "third"},
        ]
        adapted = qwen4._chat_messages(messages)
        ids = [c["id"] for m in adapted for c in m.get("tool_calls", [])]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual([m["tool_call_id"] for m in adapted if m["role"] == "tool"], ids)

    def test_cancellation_interrupts_stalled_generation(self):
        cancel = threading.Event()

        request_seen = threading.Event()

        def stop():
            deadline = time.monotonic() + 3
            while not (self.folder / "incoming.json").exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            if (self.folder / "incoming.json").exists():
                request_seen.set()
            cancel.set()

        watcher = threading.Thread(target=stop)
        watcher.start()
        started = time.monotonic()
        try:
            with self.assertRaises(Cancelled):
                list(
                    self.client.chat_stream(
                        qwen4.MODEL, [{"role": "user", "content": "stall"}], cancel=cancel
                    )
                )
        finally:
            watcher.join()
        self.assertTrue(request_seen.is_set(), "cancellation must exercise a pending HTTP request")
        self.assertLess(time.monotonic() - started, 3.5)
        self.assert_cleanup()

    def test_unfinished_and_tool_streams_are_rejected(self):
        examples = [
            b"data: [DONE]\n",
            b'data: {"choices":[]}\n',
            b'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n',
            b'data: {"choices":[{"delta":{"tool_calls":[{}]},"finish_reason":null}]}\n',
            b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n',
        ]
        for data in examples:
            with self.subTest(data=data), self.assertRaises(StreamError):
                list(qwen4._read_events(BytesIO(data)))

    def test_limited_generation_propagates_through_turn_without_ending_runner(self):
        with self.client.qwen_turn(threading.Event()) as turn:
            messages = [{"role": "user", "content": "Limited fixture"}]
            stream = turn.chat_stream(messages, greedy=True)
            self.assertEqual(next(stream)["message"]["content"], "Partial")
            self.assertEqual(next(stream)["message"]["content"], " draft")
            with self.assertRaises(qwen4.ResponseLimit):
                next(stream)
            self.assertIsNone(turn.deadline)
            next_task = list(turn.chat_stream([{"role": "user", "content": "Second fixture"}]))
            self.assertEqual(next_task[0]["message"]["content"], "Cedar")
            self.assertTrue(next_task[-1]["done"])
        self.assert_cleanup()

    def test_confirmed_text_limit_preserves_visible_frames_and_final_timings(self):
        data = (
            b'data: {"choices":[{"delta":{"reasoning_content":"internal"}}]}\n'
            b'data: {"choices":[{"delta":{"content":"Draft"}}]}\n'
            b'data: {"choices":[{"delta":{"content":" fragment"},"finish_reason":"length"}],'
            b'"timings":{"predicted_n":2048,"predicted_ms":68900}}\n\n'
            b": keepalive\n"
            b"data: [DONE]\n"
        )
        stream = qwen4._read_events(BytesIO(data))
        first, last = next(stream), next(stream)
        self.assertFalse(first["done"] or last["done"])
        self.assertEqual(first["message"]["content"] + last["message"]["content"], "Draft fragment")
        with self.assertRaises(qwen4.ResponseLimit) as caught:
            next(stream)
        self.assertIsInstance(caught.exception, StreamError)
        self.assertEqual(caught.exception.timings, {"predicted_n": 2048, "predicted_ms": 68900})
        self.assertNotIn("internal", str(caught.exception))
        self.assertNotIn("Draft", str(caught.exception))

    def test_confirmed_limit_never_promotes_reasoning_or_malformed_stats(self):
        for timings in (b"", b',"timings":[]', b',"timings":null'):
            record = (
                b'data: {"choices":[{"delta":{"content":null,"reasoning_content":"hidden"},'
                b'"finish_reason":"length"}]' + timings + b"}\ndata: [DONE]\n"
            )
            with self.subTest(timings=timings), self.assertRaises(qwen4.ResponseLimit) as caught:
                next(qwen4._read_events(BytesIO(record)))
            self.assertIsNone(caught.exception.timings)

    def test_incomplete_malformed_or_tool_streams_never_signal_recoverable_limit(self):
        limit = b'data: {"choices":[{"delta":{"content":"note"},"finish_reason":"length"}]}\n'
        done = b"data: [DONE]\n"
        tool = (
            b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,'
            b'"function":{"name":"read_file","arguments":"{"}}]}}]}\n'
        )
        for data, tools in (
            (limit, ()),
            (limit + limit + done, ()),
            (limit + b"data: invalid\n" + done, ()),
            (limit.replace(b'"note"', b"42") + done, ()),
            (limit.replace(b'"content":"note"', b'"function_call":{}') + done, ()),
            (limit + done, {"read_file"}),
            (tool + limit + done, {"read_file"}),
            (tool + limit + done, ()),
        ):
            with self.subTest(data=data, tools=tools), self.assertRaises(StreamError) as caught:
                list(qwen4._read_events(BytesIO(data), tools))
            self.assertNotIsInstance(caught.exception, qwen4.ResponseLimit)

    def test_unexpected_roles_and_refusals_never_become_answers_or_partial_drafts(self):
        for field in (
            {"role": "tool"},
            {"role": "user"},
            {"role": None},
            {"refusal": "Refused"},
            {"refusal": {"message": "Refused"}},
        ):
            for finish in ("length", "stop"):
                delta = {"content": "Untrusted", **field}
                frame = {"choices": [{"delta": delta, "finish_reason": finish}]}
                raw = b"data: " + json.dumps(frame).encode() + b"\ndata: [DONE]\n"
                with (
                    self.subTest(field=field, finish=finish),
                    self.assertRaises(StreamError) as caught,
                ):
                    next(qwen4._read_events(BytesIO(raw)))
                self.assertNotIsInstance(caught.exception, qwen4.ResponseLimit)
        for empty in (b"null", b'""'):
            raw = (
                b'data: {"choices":[{"delta":{"role":"assistant","refusal":'
                + empty
                + b',"content":"Cedar"},"finish_reason":"stop"}]}\ndata: [DONE]\n'
            )
            answer, done = qwen4._read_events(BytesIO(raw))
            self.assertEqual(answer["message"]["content"], "Cedar")
            self.assertTrue(done["done"])

    def test_reasoning_frames_keep_timings_without_exposing_internal_text(self):
        data = (
            b'data: {"choices":[{"delta":{"reasoning_content":"internal"}}]}\n'
            b'data: {"choices":[{"delta":{"content":null,"reasoning_content":"private"}}],'
            b'"timings":{"predicted_n":2}}\n'
            b'data: {"choices":[{"delta":{"content":"Cedar"},"finish_reason":"stop"}]}\n'
            b"data: [DONE]\n"
        )
        callbacks = []
        interim, visible, done = qwen4._read_events(
            BytesIO(data), on_reasoning=lambda: callbacks.append("thinking")
        )
        self.assertEqual(callbacks, ["thinking"])
        self.assertEqual(interim["timings"], {"predicted_n": 2})
        self.assertEqual(interim["message"], {"role": "assistant", "content": ""})
        self.assertEqual(visible["message"], {"role": "assistant", "content": "Cedar"})
        self.assertEqual(done, {"message": {}, "done": True})
        for invalid in (b"null", b"{}", b"false"):
            with self.subTest(invalid=invalid), self.assertRaises(StreamError):
                list(qwen4._read_events(BytesIO(data.replace(b'"private"', invalid))))

    def test_cumulative_decode_timings_survive_stream_translation(self):
        interim = {"predicted_n": 2, "predicted_ms": 50.178, "predicted_per_second": 19.929}
        final = {"predicted_n": 3, "predicted_ms": 100, "predicted_per_second": 20}
        frames = [
            {
                "choices": [{"delta": {"content": "two tokens"}, "finish_reason": None}],
                "timings": interim,
            },
            {"choices": [{"delta": {}, "finish_reason": "stop"}], "timings": final},
        ]
        data = b"".join(b"data: " + json.dumps(f).encode() + b"\n\n" for f in frames)
        first, done = qwen4._read_events(BytesIO(data + b"data: [DONE]\n\n"))
        self.assertEqual(first["message"]["content"], "two tokens")
        self.assertEqual(first["timings"], interim)
        self.assertEqual(done, {"message": {}, "done": True, "timings": final})
        interrupted = qwen4._read_events(BytesIO(data))
        next(interrupted)
        with self.assertRaises(StreamError):
            next(interrupted)

    def test_think_requests_reasoning_only_after_a_forced_tool_lookup(self):
        settings = Settings(
            self.root / "db",
            self.root / "work",
            self.root / "db/test.db",
            "http://127.0.0.1:1",
            qwen4.MODEL,
            "test",
            4,
            20,
            tool_policy="read-only",
        )
        agent = JarvisAgent.create(settings)
        conversation = agent.new_conversation()
        call = {"function": {"name": "read_file", "arguments": {"path": "sample.txt"}}}
        (settings.workspace / "sample.txt").write_text("A short note")
        with (
            patch.object(agent, "_context", return_value=("", [])),
            patch("jarvis.routing.available_memory_gib", return_value=24),
            patch.object(
                qwen4.ModelTurn,
                "chat_stream",
                side_effect=[
                    iter([{"message": {"tool_calls": [call]}, "done": True}]),
                    iter([{"message": {"content": "A short note"}, "done": True}]),
                ],
            ) as provider,
        ):
            agent.ask(
                "Use read_file on sample.txt",
                conversation,
                lambda *_: False,
                model=qwen4.MODEL,
                think=True,
            )
            first, second = provider.call_args_list
            self.assertEqual(first.kwargs, {"required_tool": "read_file"})
            self.assertEqual(second.kwargs, {"greedy": True, "reason": True})

    def test_agent_preserves_evidence_and_rejects_out_of_policy_tool(self):
        settings = Settings(
            self.root / "db",
            self.root / "workspace",
            self.root / "db/test.db",
            "http://127.0.0.1:1",
            "qwen3.5:4b",
            "test",
            2,
            20,
            tool_policy="read-only",
        )
        agent = JarvisAgent.create(settings)
        conversation = agent.new_conversation()
        argument = {
            "function": {"name": "write_file", "arguments": {"path": "unexpected", "content": "x"}}
        }
        with (
            patch.object(agent, "_context", return_value=("Evidence [K1] describes Cedar.", [])),
            patch("jarvis.routing.available_memory_gib", return_value=24),
            patch.object(agent.tools, "execute") as execute,
            patch.object(
                agent.ollama,
                "chat_stream",
                return_value=iter([{"message": {"tool_calls": [argument]}, "done": True}]),
            ) as provider,
        ):
            with self.assertRaisesRegex(StreamError, "outside the active tool policy"):
                agent.ask(
                    "Explain the evidence", conversation, lambda *_: True, model="jarvis-qwen4"
                )
            exposed = {t["function"]["name"] for t in provider.call_args.args[2]}
            self.assertIn("read_file", exposed)
            self.assertNotIn("write_file", exposed)
            self.assertNotIn("run_command", provider.call_args.args[1][0]["content"])
            self.assertIn("[K1]", provider.call_args.args[1][0]["content"])
            execute.assert_not_called()
