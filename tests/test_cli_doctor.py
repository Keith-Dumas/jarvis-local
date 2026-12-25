"""Diagnostics use saved settings and synthetic inventories, without starting models."""

from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from unittest.mock import patch

import test_release

from jarvis import cli, qwen4
from jarvis.model_controls import save_policy, save_token_budget
from jarvis.ollama import OllamaClient, OllamaError
from jarvis.routing import MODELS

EMBED = "embeddinggemma:latest"


class DoctorTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.settings = replace(
            self.settings, chat_model=MODELS[1], embed_model="embeddinggemma", auto_route=True
        )
        save_token_budget(self.db, 16384, 4096)
        save_token_budget(self.db, 1048576, 32768, native=True)
        self.enterContext(patch.object(cli.CommandSandbox, "doctor", return_value=(True, "ok")))
        self.enterContext(patch.object(cli, "available_memory_gib", return_value=40))

    def diagnose(self, *, native=(), ollama=(EMBED,), settings=None, expected=0):
        output = StringIO()
        args = cli.build_parser().parse_args(["doctor"])
        with (
            redirect_stdout(output),
            patch.object(qwen4, "installed_models", return_value=list(native)),
            patch.object(OllamaClient, "_request") as request,
        ):
            if ollama is None:
                request.side_effect = OllamaError("offline")
            else:
                request.return_value = {"models": [{"name": name} for name in ollama]}
            status = args.handler(settings or self.settings, args)
        request.assert_called_once_with("GET", "/api/tags")
        self.assertEqual(status, expected, output.getvalue())
        return output.getvalue()

    def test_saved_native_policy_needs_only_that_checkpoint_and_embedding_model(self):
        for policy, model in (
            ("qwen4", qwen4.MODEL),
            ("qwen4_abliterated", qwen4.ABLITERATED_MODEL),
        ):
            with self.subTest(policy=policy):
                save_policy(self.db, policy)
                text = self.diagnose(native=[model])
                self.assertIn(f"{model} [ok]", text)
                self.assertIn("embeddinggemma [ok]", text)
                self.assertIn("context: 1048576 tokens", text)
                self.assertIn("32768", text)
                self.assertNotIn("ollama pull", text)
                for name in MODELS:
                    self.assertNotIn(name, text)

    def test_manual_native_alias_overrides_saved_policy(self):
        save_policy(self.db, "qwen4")
        settings = replace(
            self.settings,
            auto_route=False,
            chat_model=qwen4.ABLITERATED_MODEL.removesuffix(":latest"),
        )
        text = self.diagnose(settings=settings, native=[qwen4.ABLITERATED_MODEL])
        self.assertIn("context: 1048576 tokens", text)
        self.assertNotIn(qwen4.MODEL, text)

    def test_manual_ollama_ignores_saved_native_policy(self):
        save_policy(self.db, "qwen4_abliterated")
        settings = replace(self.settings, auto_route=False, chat_model="my-chat")
        text = self.diagnose(settings=settings, ollama=(EMBED, "my-chat:latest"))
        self.assertIn("my-chat [ok]", text)
        self.assertIn("context: 16384 tokens", text)
        self.assertIn("4096", text)
        self.assertNotIn("qwen4", text)
        text = self.diagnose(settings=settings, expected=1)
        self.assertIn("ollama pull my-chat", text)
        self.assertEqual(text.count("ollama pull"), 1)

    def test_ollama_tag_cannot_substitute_for_a_missing_native_checkpoint(self):
        save_policy(self.db, "qwen4_abliterated")
        text = self.diagnose(
            native=[qwen4.MODEL], ollama=(EMBED, qwen4.ABLITERATED_MODEL), expected=1
        )
        self.assertIn(f"{qwen4.ABLITERATED_MODEL} [missing]", text)
        self.assertIn("GGUF", text)
        self.assertNotIn("ollama pull", text)

    def test_missing_embeddings_are_diagnosed_separately_from_native_chat(self):
        save_policy(self.db, "qwen4")
        text = self.diagnose(native=[qwen4.MODEL], ollama=(), expected=1)
        self.assertIn("ollama pull embeddinggemma", text)
        self.assertEqual(text.count("ollama pull"), 1)
        text = self.diagnose(native=[qwen4.MODEL], ollama=None, expected=1)
        self.assertIn("unavailable", text)
        self.assertIn(f"{qwen4.MODEL} [ok]", text)
        self.assertNotIn("ollama pull", text)

    def test_classic_inventory_and_shared_budget(self):
        text = self.diagnose(ollama=(*MODELS, EMBED))
        self.assertIn("context: 16384 tokens", text)
        self.assertNotIn("ollama pull", text)
        text = self.diagnose(ollama=None, expected=1)
        self.assertIn("unavailable", text)
        self.assertNotIn("ollama pull", text)

    def test_tier_or_adaptive_policy_reports_the_usable_fallback(self):
        for policy in ("fast", "adaptive"):
            with self.subTest(policy=policy):
                save_policy(self.db, policy)
                text = self.diagnose(ollama=(MODELS[0], EMBED))
                self.assertIn(f"{MODELS[0]} [ok]", text)
                self.assertNotIn("ollama pull", text)
                text = self.diagnose(expected=1)
                self.assertIn("Chat unavailable", text)
