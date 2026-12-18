"""Installer retry and preservation contracts; no network or real model writes."""

import contextlib
import dataclasses
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.config import Settings

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/setup_model_tiers.py"
SPEC = importlib.util.spec_from_file_location("tier_installer", SCRIPT)
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


class ModelSetupTests(unittest.TestCase):
    def run_installer(self, replies, tier="fast"):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = dataclasses.replace(Settings.from_env(), home=root)
            responses = [io.BytesIO(reply.encode()) for reply in replies]
            with (
                patch.object(installer.Settings, "from_env", return_value=settings),
                patch.object(installer.urllib.request, "urlopen", side_effect=responses) as http,
                patch.object(installer.time, "sleep"),
                patch("sys.argv", [str(SCRIPT), tier]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                error = None
                try:
                    installer.main()
                except RuntimeError as exc:
                    error = str(exc)
                state_path = root / "model-setup" / (tier + ".json")
                state = json.loads(state_path.read_text())
                mode = state_path.stat().st_mode & 0o777
            return state, http.call_args_list, error, mode

    def test_existing_alias_is_preserved_without_pull_or_create(self):
        state, calls, error, mode = self.run_installer(
            ['{"models":[{"name":"jarvis-fast:latest"}]}']
        )
        self.assertEqual(state["phase"], "installed")
        self.assertEqual(len(calls), 1)
        self.assertIsNone(error)
        self.assertEqual(mode, 0o600)

    def test_interrupted_pull_retries_before_registering(self):
        state, calls, error, _ = self.run_installer(
            [
                '{"models":[]}',
                '{"status":"pulling","completed":12}\n',
                '{"status":"success"}\n',
                '{"status":"success"}',
            ]
        )
        self.assertEqual(state["phase"], "installed")
        self.assertFalse(state["runtime_verified"])
        self.assertIsNone(error)
        self.assertEqual(
            [call.args[0].full_url.rsplit("/", 1)[1] for call in calls],
            ["tags", "pull", "pull", "create"],
        )
        payload = json.loads(calls[-1].args[0].data)
        self.assertEqual(payload["from"], "qwen3.5:4b")
        self.assertEqual(payload["parameters"]["num_ctx"], 8192)

    def test_exhausted_pull_persists_error_and_never_creates_alias(self):
        state, calls, error, _ = self.run_installer(
            [
                '{"models":[]}',
                *['{"error":"connection lost"}\n'] * 3,
            ]
        )
        self.assertEqual(state["phase"], "error")
        self.assertEqual(error, "connection lost")
        self.assertTrue(all(not call.args[0].full_url.endswith("/create") for call in calls))

    def test_installed_base_is_reused_with_measured_tier_parameters(self):
        state, calls, error, _ = self.run_installer(
            ['{"models":[{"name":"qwen3.5:9b-q8_0"}]}', '{"status":"success"}'],
            tier="balanced",
        )
        self.assertEqual(state["phase"], "installed")
        self.assertIsNone(error)
        self.assertEqual(len(calls), 2)
        payload = json.loads(calls[-1].args[0].data)
        self.assertEqual(payload["parameters"]["num_gpu"], 18)
        self.assertEqual(payload["parameters"]["num_ctx"], 8192)


if __name__ == "__main__":
    unittest.main()
