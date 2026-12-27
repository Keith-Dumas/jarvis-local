"""Private local Qwen lifecycle, resource coordination and prompt budgets."""

import json
import threading
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import test_qwen4
import test_release

from jarvis import model_controls, qwen4
from jarvis.agent import JarvisAgent, compact_search_history
from jarvis.ingestion import Ingester
from jarvis.ollama import OllamaClient
from jarvis.warm_runner import release_idle
from jarvis.web import LocalServer, WebApp


class WarmWebFixture(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        super().setUp()
        self.runner = self.root / "fake-runner"
        self.runner.write_text(test_qwen4.FAKE_RUNNER)
        self.runner.chmod(0o700)
        self.enterContext(
            patch.object(qwen4, "assets", return_value=(self.runner, self.root / "fake.gguf"))
        )
        self.enterContext(
            patch.object(qwen4, "memory_snapshot", return_value={"available_gib": 40})
        )
        self.enterContext(
            patch.object(
                qwen4,
                "gpu_snapshot",
                return_value={
                    "state": "observed",
                    "devices": [{"total_vram_bytes": 6141 * 2**20, "used_vram_bytes": 400 * 2**20}],
                },
            )
        )
        self.enterContext(patch("jarvis.routing.available_memory_gib", return_value=40))
        self.enterContext(
            patch("jarvis.warm_runner.memory_snapshot", return_value={"available_gib": 40})
        )
        self.agent = JarvisAgent.create(replace(self.settings, auto_route=True, import_watch=False))
        model_controls.save_policy(self.db, "qwen4_abliterated")
        model_controls.save_token_budget(self.db, 1048576, 32768, native=True)
        self.app = WebApp(self.agent, "test-auth" * 5)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.model = {"model": qwen4.ABLITERATED_MODEL}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        super().tearDown()

    def api(self, path, data=None, status=200):
        actual, body, _ = self.request("/api/" + path, data)
        self.assertEqual(actual, status, body)
        return json.loads(body)

    def ready(self):
        until = time.monotonic() + 4
        while time.monotonic() < until:
            state = self.api("model-state")
            if not state["loading"] and not state["active"]:
                self.assertIsNone(state["error"])
                return state["idle"]
            time.sleep(0.02)
        self.fail("The runner did not settle")

    def launch(self):
        self.api("model-load", self.model, 202)
        self.assertEqual(self.ready()["context_tokens"], 65536)
        return json.loads((self.root / "launch.json").read_text())

    def ask(self, conv=None):
        job = self.api("chat", {"prompt": "Which site?", "conversation_id": conv}, 202)
        code, events, _ = self.request("/api/events/" + job["id"])
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(events.splitlines()[-1])["answer"], "Cedar")
        self.assertIsNotNone(self.ready())
        return job["conversation_id"]


class WarmWebTests(WarmWebFixture):
    def test_keep_ready_preloads_once_and_manual_unload_wins(self):
        with patch("jarvis.warm_runner.on_ac", return_value=True):
            self.assertFalse(self.api("voice")["keep_ready"])
            self.api("voice/ready", {"enabled": "true"}, 400)
            self.api("voice/ready", {"enabled": True})
            self.assertTrue(self.ready()["on_ac"])
            self.assertTrue(self.api("voice")["keep_ready"])
            self.api("model-unload", self.model)
            self.assertIsNone(self.ready())
            self.assertTrue(self.api("voice")["keep_ready"])
            self.assertIsNone(self.ready())
            self.app.preload_on_ac()
            self.assertTrue(self.ready()["on_ac"])
            self.api("voice/ready", {"enabled": False})
            self.assertFalse(self.ready().get("on_ac"))
            self.assertFalse(self.api("voice")["keep_ready"])

    def test_keep_ready_skips_preload_on_battery_and_is_persistent(self):
        with patch("jarvis.warm_runner.on_ac", return_value=False):
            self.api("voice/ready", {"enabled": True})
            self.assertIsNone(self.ready())
            other = WebApp(self.agent, "test-auth" * 5)
            self.addCleanup(other.executor.shutdown)
            self.assertTrue(other.warm.keep_ready)
            other.preload_on_ac()
            self.assertIsNone(other.loading)

    def test_stale_cancel_cannot_unload_a_finished_model(self):
        self.launch()
        for intent in ("cancel", None, False, "something-else"):
            self.api("model-unload", self.model | {"intent": intent}, 400)
            self.assertIsNotNone(self.ready())
        self.api("model-unload", self.model | {"intent": "unload"})
        self.assertIsNone(self.ready())

    def test_stale_unload_cannot_cancel_a_new_load(self):
        with (
            patch.object(self.app, "loading", self.model["model"]),
            patch.object(self.app, "load_cancel", threading.Event()),
        ):
            self.api("model-unload", self.model | {"intent": "unload"}, 400)
            self.assertFalse(self.app.load_cancel.is_set())
            self.api("model-unload", self.model | {"intent": "cancel"})
            self.assertTrue(self.app.load_cancel.is_set())

    def test_model_controls_respect_local_agent_reservation_between_stages(self):
        self.launch()
        budget = dict(scope="qwen4", context_tokens=8192, response_tokens=4096)
        with patch.object(self.app.team, "running", dict(_selected=["local", "one"])):
            state = self.api("model-state")
            self.assertTrue(state["agent_running"])
            self.assertTrue(state["agent_uses_laptop"])
            self.api("model-settings", budget, 400)
            self.api("model-settings", dict(policy="classic"), 400)
            self.api("model-unload", self.model, 400)
            self.api("model-load", self.model, 400)
            self.assertIsNotNone(self.api("model-state")["idle"])
        with patch.object(self.app.team, "running", dict(_selected=["one"])):
            state = self.api("model-state")
            self.assertTrue(state["agent_running"])
            self.assertFalse(state["agent_uses_laptop"])
            self.api("model-unload", self.model)
        self.assertFalse(self.api("model-state")["agent_running"])

    def test_preload_reuse_new_chat_isolation_and_unload(self):
        launch = self.launch()
        self.assertFalse((self.root / "incoming.json").exists())
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM messages").fetchone()[0], 0)
        self.assertIn("draft-mtp", launch["args"])
        chat = self.ask()
        self.ask(chat)
        request = json.loads((self.root / "incoming.json").read_text())
        self.assertEqual(request["max_tokens"], 32768)
        self.assertEqual(len(request["messages"]), 4)
        self.assertEqual(
            (self.root / "request-launches.txt").read_text().splitlines(), [launch["address"]] * 2
        )
        self.ask()
        self.assertFalse(Path(launch["address"]).exists())
        latest = json.loads((self.root / "launch.json").read_text())
        self.api("model-unload", self.model)
        self.assertFalse(Path(latest["address"]).exists())
        self.assertIsNone(self.ready())

    def test_slot_reset_retains_weights_and_discards_cross_chat_cache(self):
        # Emulate the b12977 erase endpoint. No request may reach the next
        # conversation until the runner has positively acknowledged erasure.
        hook = """
        if self.path == "/slots/0?action=erase":
            assert body == {}
            with (folder / "erases.txt").open("a") as erases:
                erases.write(address + chr(10))
            self.send_response(200)
            self.end_headers()
            self.wfile.write((folder / "slot-reply").read_bytes())
            return
"""
        self.runner.write_text(
            test_qwen4.FAKE_RUNNER.replace(
                '        (folder / "incoming.json")', hook + '        (folder / "incoming.json")'
            )
        )
        ack = self.root / "slot-reply"
        ack.write_text('{"id_slot":0,"n_erased":57}')
        launch = self.launch()
        self.assertEqual(launch, self.launch())
        self.assertGreater(self.ready()["idle_seconds_left"], 1720)
        args = launch["args"]
        self.assertIn("--no-slots", args)
        slots = Path(args[args.index("--slot-save-path") + 1])
        self.assertEqual(slots.parent, Path(launch["address"]).parent)
        self.assertEqual(slots.stat().st_mode & 0o777, 0o500)
        first = self.ask()
        self.assertEqual(launch, self.launch())
        self.ask(first)
        self.assertFalse((self.root / "erases.txt").exists())
        second = self.ask()
        self.assertNotEqual(first, second)
        self.assertEqual(len(json.loads((self.root / "incoming.json").read_text())["messages"]), 2)
        self.ask(first)
        self.assertEqual(
            (self.root / "erases.txt").read_text().splitlines(), [launch["address"]] * 2
        )
        self.assertEqual(
            (self.root / "request-launches.txt").read_text().splitlines(), [launch["address"]] * 4
        )
        self.assertEqual(list(slots.iterdir()), [])
        # Malformed replies must never allow a cross-chat handoff.
        for response in [
            "not-json",
            " ",
            '{"id_slot":0,"n_erased":-1}',
            '{"id_slot":1,"n_erased":1}',
            '{"id_slot":0,"n_erased":true}',
            '{"id_slot":false,"n_erased":1}',
            '{"id_slot":0,"n_erased":1,"error":"bad"}',
            '{"id_slot":0,"n_erased":1}' + " " * 512,
        ]:
            with self.subTest(response=response):
                ack.write_text(response)
                self.assertFalse(self.app.warm.turn.clear_prompt())
        self.ask()
        self.assertFalse(slots.exists())
        self.assertNotEqual(
            launch["address"], json.loads((self.root / "launch.json").read_text())["address"]
        )

    def test_direct_readbacks_neither_evict_nor_send_a_prompt(self):
        launch = self.launch()
        for prompt in ["What is my name?", "Show my approved memories", "Continue"]:
            job = self.api("chat", {"prompt": prompt, "conversation_id": None}, 202)
            code, events, _ = self.request("/api/events/" + job["id"])
            self.assertEqual(code, 200)
            self.assertIn("answer", json.loads(events.splitlines()[-1]))
            self.assertIsNotNone(self.ready())
        self.assertFalse((self.root / "incoming.json").exists())
        self.ask()
        self.assertEqual(
            (self.root / "request-launches.txt").read_text().splitlines(), [launch["address"]]
        )

    def test_semantic_retrieval_keeps_qwen_and_preserves_embedding_defaults(self):
        note = self.workspace / "note.txt"
        note.write_text("Cedar site")
        Ingester(self.db, self.provider, "test-embed").ingest(note)
        launch = self.launch()
        with (
            patch.object(
                self.agent.database, "history", side_effect=AssertionError("Pinned routing")
            ),
            patch.object(
                OllamaClient, "_request", return_value={"embeddings": [[1.0, 0.0]]}
            ) as embed,
        ):
            conv = self.ask()
            self.ask(conv)
            self.assertEqual(embed.call_count, 2)
            for call in embed.call_args_list:
                self.assertEqual(call.args[1], "/api/embed")
                self.assertEqual(call.args[2]["options"], {"num_gpu": 0})
            self.agent.ollama.embed("test-embed", ["other"])
            self.assertNotIn("options", embed.call_args.args[2])
        self.assertEqual(
            (self.root / "request-launches.txt").read_text().splitlines(), [launch["address"]] * 2
        )

    def test_resaving_unchanged_settings_keeps_the_loaded_model(self):
        launch = self.launch()
        self.api("model-settings", {"policy": "qwen4_abliterated"})
        budget = {"scope": "qwen4", "context_tokens": 1048576, "response_tokens": 32768}
        self.api("model-settings", budget)
        self.assertIsNotNone(self.ready())
        chat = self.ask()
        self.assertEqual(json.loads((self.root / "launch.json").read_text()), launch)
        shorter = {**budget, "response_tokens": 8192}
        self.api("model-settings", shorter)
        self.assertIsNotNone(self.ready())
        self.ask(chat)
        self.assertEqual(json.loads((self.root / "incoming.json").read_text())["max_tokens"], 8192)
        self.assertEqual(
            (self.root / "request-launches.txt").read_text().splitlines(), [launch["address"]] * 2
        )
        self.api("model-settings", {**shorter, "context_tokens": 131072})
        self.assertIsNone(self.ready())
        self.assertFalse(Path(launch["address"]).exists())

    def test_quick_limits_report_both_scopes_without_checking_hardware(self):
        with (
            patch.object(self.app.display_inventory, "models") as models,
            patch.object(self.app.display_inventory, "gpu") as gpu,
        ):
            current = self.api("chat-tokens")
            self.assertEqual(current["qwen4_budget"]["response_tokens"], 32768)
            self.assertEqual(current["qwen4_limit"], qwen4.MAX_CONTEXT)
            self.assertEqual(current["token_limits"]["response_max"], 32768)
            shorter = {"scope": "shared", "context_tokens": 8192, "response_tokens": 512}
            profiles = self.api("model-settings", shorter)["profiles"]
            self.assertEqual(profiles["qwen4_budget"], current["qwen4_budget"])
            self.assertEqual(profiles["token_budget"]["response_tokens"], 512)
            self.assertEqual(profiles["token_budget"], self.api("chat-tokens")["token_budget"])
            models.assert_not_called()
            gpu.assert_not_called()

    def test_new_checkpoint_releases_previous_weights(self):
        launch = self.launch()
        self.model = {"model": qwen4.MODEL}
        second = self.launch()
        self.assertFalse(Path(launch["address"]).exists())
        self.assertNotEqual(launch["address"], second["address"])
        self.assertEqual(self.ready()["name"], qwen4.MODEL)

    def test_memory_pressure_releases_resident_runner(self):
        launch = self.launch()
        with patch("jarvis.warm_runner.memory_snapshot", return_value={"available_gib": 9}):
            until = time.monotonic() + 4
            while self.app.warm.snapshot() and time.monotonic() < until:
                time.sleep(0.05)
        self.assertIsNone(self.ready())
        self.assertFalse(Path(launch["address"]).exists())

    def test_existing_window_uses_rendered_length_before_reloading(self):
        model_controls.save_token_budget(self.db, 131072, 8192, native=True)
        self.api("model-load", self.model, 202)
        self.assertEqual(self.ready()["context_tokens"], 16384)
        turn = self.app.warm.turn
        address = turn.address
        with patch.object(turn, "_prompt_tokens", return_value=8192) as count:
            turn._prepare_window({"messages": [{}]}, 25000, time.monotonic() + 3)
            self.assertEqual(count.call_count, 1)
        self.assertEqual(turn.address, address)
        self.assertEqual(turn.window, 16384)

    def test_preload_permissions_and_external_release(self):
        for method, data in [
            ("model-load", self.model),
            ("model-state", None),
            ("model-unload", self.model),
            ("chat-tokens", None),
        ]:
            status, *_ = self.request(
                "/api/" + method, data, {"Authorization": "Bearer " + self.app.agent_token}
            )
            self.assertEqual(status, 403)
        self.api("model-load", {"model": "unknown"}, 400)
        launch = self.launch()
        release_idle(self.db.path)
        self.assertIsNone(self.ready())
        self.assertFalse(Path(launch["address"]).exists())

    def send_during_preload(self, *, cancel):
        original = qwen4._wait_ready
        started = threading.Event()
        proceed = threading.Event()

        def gated(process, address, stop, deadline):
            started.set()
            self.assertTrue(proceed.wait(4))
            return original(process, address, stop, deadline)

        with patch.object(qwen4, "_wait_ready", side_effect=gated) as gated_mock:
            self.api("model-load", self.model, 202)
            try:
                self.assertTrue(started.wait(2))
                job = self.api("chat", {"prompt": "Which site?"}, 202)
                self.api("chat", {"prompt": "Duplicate turn"}, 400)
                self.api("model-unload", self.model, 400)
                if cancel:
                    self.api("cancel", {"id": job["id"]})
            finally:
                proceed.set()
            code, events, _ = self.request("/api/events/" + job["id"])
            self.assertEqual(code, 200)
            frames = [json.loads(line) for line in events.splitlines()]
            self.assertEqual(frames[0]["reason"], "Loading model")
            self.assertEqual(self.ready()["name"], self.model["model"])
            self.assertEqual(gated_mock.call_count, 1)
            return frames[-1]

    def test_immediate_chat_waits_for_preload_and_reuses_its_weights(self):
        self.assertEqual(self.send_during_preload(cancel=False)["answer"], "Cedar")

    def test_stop_while_waiting_does_not_send_the_prompt(self):
        self.assertIn("cancel", self.send_during_preload(cancel=True)["error"].lower())
        self.assertFalse((self.root / "incoming.json").exists())

    def test_unload_during_load_and_idle_expiry(self):
        started = threading.Event()

        def delayed(process, address, cancel, deadline):
            started.set()
            self.assertTrue(cancel.wait(2))
            raise qwen4.Cancelled("Stopped")

        with patch.object(qwen4, "_wait_ready", side_effect=delayed):
            self.api("model-load", self.model, 202)
            self.assertTrue(started.wait(1))
            self.api("model-load", self.model, 400)
            self.api("model-unload", self.model)
            self.assertIsNone(self.ready())
        self.app.warm.seconds = 0.3
        launch = self.launch()
        until = time.monotonic() + 2
        while self.app.warm.snapshot() and time.monotonic() < until:
            time.sleep(0.05)
        self.assertIsNone(self.ready())
        self.assertFalse(Path(launch["address"]).exists())


class NativeBudgetTests(test_release.Fixture):
    def test_windows_and_limits(self):
        gpu = {
            "state": "observed",
            "devices": [{"total_vram_bytes": 6141 * 2**20, "used_vram_bytes": 420 * 2**20}],
        }
        for gib, expected in [(29, 32768), (30, 131072), (32, 262144), (34, 524288), (38, 1048576)]:
            self.assertEqual(qwen4.context_capacity({"available_gib": gib}, gpu), expected)
        for size, reply, native in [
            (1048577, 8192, True),
            (1048576, 65537, True),
            (131072, 32769, False),
            (1048576, 8192, False),
        ]:
            with self.assertRaises(ValueError):
                model_controls.save_token_budget(self.db, size, reply, native=native)
        model_controls.save_token_budget(self.db, 1048576, 65536, native=True)
        self.assertEqual(
            model_controls.token_profiles(self.agent, "qwen4")["prompt_limits"]["qwen4"], 1048576
        )

    def test_previous_search_exchanges_stay_on_disk(self):
        call = {"function": {"name": "search_knowledge", "arguments": {"query": "cedar"}}}
        history = [{"role": "user", "content": "Search"}]
        for n in [5, 5, 5, 5, 3]:
            history.append({"role": "assistant", "content": "", "tool_calls": [call] * n})
            history.extend(
                [{"role": "tool", "tool_name": "search_knowledge", "content": "a" * 5900}] * n
            )
        history.append({"role": "assistant", "content": "Cedar [K1]"})
        self.assertEqual(compact_search_history(history), [history[0], history[-1]])
        self.assertEqual(len(history), 30)
        history[2] = {**history[2], "tool_name": "read_file"}
        self.assertEqual(compact_search_history(history), history[:7] + [history[-1]])
        self.assertEqual(compact_search_history(history[:-23]), history[:7])

    def test_qwen_skips_duplicate_search_requests_and_bounds_distinct_queries(self):
        calls = [
            {"function": {"name": "search_knowledge", "arguments": {"query": query}}}
            for query in ["elm", "elm", "ash", "birch", "oak", "cedar"]
        ]

        def stream(model, messages, tools, cancel):
            if messages[-1]["role"] == "user":
                yield {"message": {"tool_calls": calls}, "done": True}
            else:
                yield {"message": {"content": "All done"}, "done": True}

        with (
            patch.object(self.provider, "models", return_value=[qwen4.MODEL]),
            patch.object(self.provider, "chat_stream", side_effect=stream),
            patch("jarvis.routing.available_memory_gib", return_value=40),
            patch.object(self.tools, "execute", return_value='{"ok":true,"result":[]}') as tool,
        ):
            self.agent.ask(
                "Search these trees",
                self.agent.new_conversation(),
                lambda *_: False,
                model=qwen4.MODEL,
            )
        self.assertEqual(tool.call_count, 4)
