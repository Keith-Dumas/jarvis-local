"""First-run setup stays local and only accepts known tags."""

import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jarvis import model_setup as setup
from jarvis.routing import STARTER_MODELS, ModelRouter

ROOM = {"total_gib": 7.8, "available_gib": 4.8}


class SetupTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.settings = SimpleNamespace(home=Path(root.name), ollama_url=setup.DEFAULT)
        self.enterContext(patch.object(setup, "memory_snapshot", return_value=ROOM))
        self.enterContext(
            patch.object(setup.shutil, "disk_usage", return_value=SimpleNamespace(free=10**10))
        )
        self.enterContext(patch.object(setup, "BINARY", self.settings.home / "missing"))
        self.run_setup = setup.ModelSetup(self.settings)
        self.addCleanup(self.run_setup.close)

    def test_shortlist(self):
        self.assertEqual(self.run_setup.snapshot()["recommended"], STARTER_MODELS[1])
        self.assertEqual(setup.options({}, 10**10), [])
        self.assertEqual(setup.options(ROOM, 10**9), [])
        self.assertNotIn(
            STARTER_MODELS[-1], [c["tag"] for c in self.run_setup.snapshot()["choices"]]
        )

    def test_keep_downloaded_model_available_on_low_disk(self):
        tag = STARTER_MODELS[1]
        choices = setup.options(ROOM, 0, retained=tag, ready=True)
        self.assertEqual([item["tag"] for item in choices], [tag])
        self.assertEqual(setup.options(ROOM, 0, retained=tag, ready=False), [])

    def test_retry_marks_running_bundled_engine_for_next_login(self):
        run = self.run_setup
        run.engine = Mock()
        run.engine.poll.return_value = None
        with (
            patch.object(setup, "_available", return_value=True),
            patch.object(run, "_pull") as pull,
        ):
            run.cancel.set()
            run._run(STARTER_MODELS[0], False)
            self.assertFalse(run.marker.exists())
            run.cancel.clear()
            run._run(STARTER_MODELS[0], False)
            pull.assert_called_once_with(STARTER_MODELS[0])
            self.assertTrue(run.marker.is_file())
            self.assertEqual(run.marker.stat().st_mode & 0o777, 0o600)

    def test_remote_unavailable(self):
        self.settings.ollama_url = "https://example.invalid"
        remote = setup.ModelSetup(self.settings)
        self.assertFalse(remote.snapshot()["enabled"])
        with self.assertRaises(ValueError):
            remote.start(STARTER_MODELS[0])

    def test_rejected_before_network(self):
        with patch.object(setup, "_local") as conn:
            for tag in ("m:latest", "cloud:cloud", "../path", {}, None, STARTER_MODELS[-1]):
                with self.assertRaises(ValueError):
                    self.run_setup.start(tag)
            conn.assert_not_called()

    def test_cancel_and_single_flight(self):
        ready = threading.Event()

        def wait():
            ready.set()
            self.run_setup.cancel.wait(4)
            return False

        with patch.object(self.run_setup, "_ensure_engine", side_effect=wait):
            self.run_setup.start(STARTER_MODELS[0])
            self.assertTrue(ready.wait(2))
            with self.assertRaises(ValueError):
                self.run_setup.start(STARTER_MODELS[0])
            self.run_setup.stop()
            self.run_setup.thread.join(3)
            self.assertEqual(self.run_setup.snapshot()["phase"], "stopped")

    def test_network_status_and_retry(self):
        with (
            patch.object(setup, "_available", return_value=True),
            patch.object(setup, "_local") as local,
        ):
            conn = local.return_value
            for raw, expected in (
                (b'{"status":"fetching"}\n', "error"),
                (b'{"status":"success","error":"secret"}\n', "error"),
                (b"x" * 16385, "error"),
                (b'{"total":50,"completed":10}\n{"status":"success"}\n', "ready"),
            ):
                reply = io.BytesIO(raw)
                reply.status = 200
                conn.getresponse.return_value = reply
                self.run_setup.start(STARTER_MODELS[0])
                self.run_setup.thread.join(3)
                info = self.run_setup.snapshot()
                self.assertEqual(info["phase"], expected)
                self.assertNotIn("secret", str(info))
                method, path, body, _ = conn.request.call_args.args
                self.assertEqual((method, path), ("POST", "/api/pull"))
                self.assertEqual(json.loads(body), {"model": STARTER_MODELS[0], "stream": True})
            self.assertEqual(conn.close.call_count, 4)

    def test_only_close_our_own_engine(self):
        with (
            patch.object(setup, "_available", return_value=True),
            patch.object(setup.subprocess, "Popen") as launch,
        ):
            self.assertTrue(self.run_setup._ensure_engine())
            self.run_setup.close()
            launch.assert_not_called()
        self.run_setup.engine = Mock()
        self.run_setup.engine.poll.return_value = None
        self.run_setup.close()
        self.run_setup.engine.terminate.assert_called_once()

    def test_classic_auto_uses_the_new_model(self):
        router = ModelRouter()
        self.assertEqual(
            router.choose("Hello", [STARTER_MODELS[0]], "missing", memory_gib=3).model,
            STARTER_MODELS[0],
        )
        with self.assertRaises(ValueError):
            router.choose("Hello", [STARTER_MODELS[-1]], "missing", memory_gib=4)
        with self.assertRaises(ValueError):
            router.choose("Hello", [STARTER_MODELS[0]], "missing", memory_gib=10, policy="qwen4")
