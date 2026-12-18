"""Bounded, read-only observations, with honest unknowns and no raw runner errors."""

import json
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_release

from jarvis import runtime
from jarvis.web import Job, LocalServer, WebApp


class RuntimeObservationTests(test_release.unittest.TestCase):
    def test_no_personal_hardware_defaults(self):
        self.assertIsNone(runtime.HARDWARE_BASELINE)

    def test_phone_link_only_reports_negotiated_rates(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertEqual(runtime.iphone_usb_snapshot(base / "absent")["state"], "unavailable")
            self.assertEqual(runtime.iphone_usb_snapshot(base)["links_mbps"], [])
            for name, vendor, product in (
                ("3-1", "05ac", "iPhone"),
                ("3-2", "05ac", "Keyboard"),
                ("4-1", "1234", "iPhone"),
            ):
                device = base / name
                device.mkdir()
                (device / "idVendor").write_text(vendor)
                (device / "product").write_text(product)
                (device / "speed").write_text("10000")
                (device / "serial").write_text("private")
            self.assertEqual(
                runtime.iphone_usb_snapshot(base), {"state": "observed", "links_mbps": [10000]}
            )
            (base / "3-1" / "speed").write_text("bad")
            self.assertEqual(runtime.iphone_usb_snapshot(base)["links_mbps"], [None])

    def test_memory_total_available_and_zero_are_observations(self):
        with patch(
            "jarvis.runtime.Path.read_text",
            return_value="MemTotal: 32768000 kB\nMemAvailable: 0 kB\n",
        ):
            data = runtime.memory_snapshot()
        self.assertEqual(data["state"], "observed")
        self.assertEqual(data["total_bytes"], 32768000 * 1024)
        self.assertEqual(data["available_gib"], 0)

    def test_memory_missing_invalid_or_inconsistent_remains_unknown(self):
        for text in (
            "",
            "MemTotal: 0 kB\n",
            "MemAvailable: 12 kB\n",
            "MemTotal: 10 kB\nMemAvailable: 11 kB\n",
        ):
            with self.subTest(text=text), patch("jarvis.runtime.Path.read_text", return_value=text):
                data = runtime.memory_snapshot()
                self.assertEqual(data["state"], "unavailable")
                self.assertIsNone(data["available_bytes"])
        with patch("jarvis.runtime.Path.read_text", side_effect=OSError("private path")):
            self.assertIsNone(runtime.memory_snapshot()["total_bytes"])

    def test_runners_observed_empty_differs_from_unavailable(self):
        provider = SimpleNamespace(running_models=Mock(return_value=[]))
        self.assertEqual(runtime.runner_snapshot(provider)["state"], "observed")
        provider.running_models.assert_called_once_with(timeout=1)
        self.assertEqual(runtime.runner_snapshot(object())["state"], "unavailable")

    def test_runners_preserve_unknown_allocations_and_discard_extra_fields(self):
        provider = SimpleNamespace(
            running_models=Mock(
                return_value=[
                    {
                        "name": "model:tag",
                        "size": 9000,
                        "size_vram": None,
                        "context_length": 8192,
                        "expires_at": "later",
                        "secret": "private",
                    }
                ]
            )
        )
        item = runtime.runner_snapshot(provider)["items"][0]
        self.assertEqual(item["size_bytes"], 9000)
        self.assertIsNone(item["size_vram_bytes"])
        self.assertEqual(item["context_tokens"], 8192)
        self.assertEqual(item["state"], "loaded")
        self.assertNotIn("secret", item)

    def test_runner_invalid_inventory_is_not_partial_success(self):
        for rows in ({}, [{}], [{"name": "x\nsecret"}], [{"name": "x"}] * 129):
            with (
                self.subTest(rows=type(rows)),
                patch.object(runtime, "utc_now", return_value="now"),
            ):
                result = runtime.runner_snapshot(SimpleNamespace(running_models=lambda **_: rows))
                self.assertEqual(result["state"], "unavailable")
                self.assertEqual(result["items"], [])

    def test_runner_optional_numbers_reject_bool_negative_and_overflow(self):
        rows = [{"name": "x", "size": True, "size_vram": -1, "context_length": 2**63}]
        result = runtime.runner_snapshot(SimpleNamespace(running_models=lambda **_: rows))
        self.assertEqual(result["state"], "observed")
        self.assertIsNone(result["items"][0]["size_bytes"])
        self.assertIsNone(result["items"][0]["size_vram_bytes"])
        self.assertIsNone(result["items"][0]["context_tokens"])

    def test_provider_exceptions_never_reveal_raw_message(self):
        for exc in (RuntimeError("secret-token raw logs"), TimeoutError("secret-token raw logs")):
            provider = SimpleNamespace(running_models=Mock(side_effect=exc))
            result = runtime.runner_snapshot(provider)
            self.assertEqual(result["state"], "unavailable")
            self.assertNotIn("secret-token", json.dumps(result))
            self.assertNotIn("secret-token", runtime.public_provider_error(exc))

    def test_gpu_missing_never_runs_a_command(self):
        with (
            patch("jarvis.runtime.shutil.which", return_value=None),
            patch("jarvis.runtime.subprocess.run") as run,
        ):
            result = runtime.gpu_snapshot()
        self.assertEqual(result["state"], "unavailable")
        run.assert_not_called()

    def gpu(self, output, returncode=0):
        process = SimpleNamespace(returncode=returncode, stdout=output, stderr="secret log")
        with (
            patch("jarvis.runtime.shutil.which", return_value="/usr/bin/nvidia-smi"),
            patch("jarvis.runtime.subprocess.run", return_value=process) as run,
        ):
            result = runtime.gpu_snapshot()
        args, kwargs = run.call_args
        self.assertEqual(
            args[0],
            [
                "/usr/bin/nvidia-smi",
                "--query-gpu=name,memory.total,memory.used",
                "--format=csv,noheader,nounits",
            ],
        )
        self.assertEqual(kwargs["timeout"], 2)
        return result

    def test_gpu_reads_vram_bytes_and_can_keep_used_unknown(self):
        result = self.gpu("EXAMPLE GPU, 6141, 1024\n")
        self.assertEqual(result["state"], "observed")
        self.assertEqual(result["devices"][0]["total_vram_bytes"], 6141 * 1024**2)
        self.assertEqual(result["devices"][0]["used_vram_bytes"], 1024 * 1024**2)
        self.assertIsNone(self.gpu("EXAMPLE GPU, 6141, N/A\n")["devices"][0]["used_vram_bytes"])

    def test_gpu_invalid_or_failed_status_is_generic(self):
        for output in (
            "",
            "NVIDIA, 5, 6",
            "NVIDIA, NaN, 0",
            "NVIDIA, inf, 0",
            "NVIDIA, -1, 0",
            "X, 1",
            "X, 1, 0\n" * 9,
            "secret" * 4000,
        ):
            with self.subTest(output=output[:30]):
                result = self.gpu(output)
                self.assertEqual(result["state"], "unavailable")
                self.assertEqual(result["devices"], [])
                self.assertNotIn("secret", json.dumps(result))
        self.assertEqual(self.gpu("secret", 1)["state"], "unavailable")

    def test_gpu_timeout_does_not_expose_command_output(self):
        with (
            patch("jarvis.runtime.shutil.which", return_value="nvidia-smi"),
            patch(
                "jarvis.runtime.subprocess.run",
                side_effect=subprocess.TimeoutExpired(
                    "secret command", 2, output="secret response"
                ),
            ),
        ):
            result = runtime.gpu_snapshot()
        self.assertEqual(result["error_code"], "timeout")
        self.assertNotIn("secret", json.dumps(result))


class RuntimeWebTests(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        super().setUp()
        self.app = WebApp(self.agent, "test-token-" * 5)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        super().tearDown()

    def test_observation_routes_require_auth_and_origin_guard(self):
        for path in ("/api/runtime", "/api/recovery/state"):
            self.assertEqual(self.request(path, headers={"Authorization": ""})[0], 403)
            self.assertEqual(self.request(path, headers={"Origin": "https://evil.example"})[0], 403)

    def test_runtime_read_only_no_inference_or_approved_memory_writes(self):
        with self.db.connect() as connection:
            before = connection.total_changes
            rows = connection.execute("SELECT * FROM app_settings").fetchall()
        with (
            patch(
                "jarvis.runtime.gpu_snapshot", return_value={"state": "unavailable", "devices": []}
            ) as gpu,
            patch("jarvis.model_controls.gpu_snapshot") as duplicate_gpu,
            patch.object(self.provider, "models", side_effect=RuntimeError("secret raw error")),
        ):
            status, body, _ = self.request("/api/runtime")
        gpu.assert_called_once_with()
        duplicate_gpu.assert_not_called()
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertIsNone(data["hardware_baseline"])
        self.assertEqual(data["models"]["hardware"]["gpu_state"], data["gpu"]["state"])
        self.assertFalse(data["service"]["active_chat"])
        self.assertIsNone(data["service"]["waiting"])
        self.assertNotIn("secret", body.decode())
        self.assertEqual(self.provider.received, [])
        self.assertEqual(self.provider.embedding_calls, 0)
        self.assertEqual(self.db.list_memories(), [])
        with self.db.connect() as connection:
            self.assertEqual(rows, connection.execute("SELECT * FROM app_settings").fetchall())
            self.assertEqual(before, connection.total_changes)

    def test_runtime_mirrors_active_wait_without_fabricating_runner_state(self):
        job = Job("sample", 12)
        job.waiting = {
            "type": "waiting",
            "phase": "model_readiness",
            "state": "waiting",
            "elapsed_seconds": 1,
        }
        with self.app.lock:
            self.app.jobs[job.id] = job
            self.app.active = job.id
        with patch(
            "jarvis.runtime.gpu_snapshot", return_value={"state": "unavailable", "devices": []}
        ):
            status, body, _ = self.request("/api/runtime")
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(data["service"]["waiting"], job.waiting)
        self.assertEqual(data["service"]["active_conversation_id"], 12)
        self.assertEqual(data["runners"]["state"], "unavailable")
