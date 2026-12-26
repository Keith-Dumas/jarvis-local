"""Synthetic files only. Never ask the real user service manager to start a job."""

import hashlib
import json
import os
import runpy
import tempfile
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock


class ResumeAI(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = Path(__file__).resolve().parents[1] / "deploy/agents/resume_ai.py"
        self.code = SimpleNamespace(**runpy.run_path(str(script)))
        self.agent = self.home / ".local/share/jarvis-agent"
        self.compute = self.agent.parent / "jarvis-compute"
        self.unit = self.home / ".config/systemd/user/jarvis-agent.service"
        for directory in (self.agent / "run", self.compute / "run", self.unit.parent):
            directory.mkdir(mode=0o700, parents=True)
            directory.parent.chmod(0o700)
        self.unit.write_text(self.code.START + "\n")
        for path in (
            self.agent / "worker.py",
            self.compute / "worker.py",
            self.compute / "role_switch.py",
        ):
            path.write_text("test")
        self.marker = self.compute / "run/ai-role.json"
        self.set_lease(int(time.time()) + 90)
        self.worker = SimpleNamespace(
            RUN=self.compute / "run", model_active=Mock(return_value=False)
        )
        self.role = SimpleNamespace(
            UNIT=self.unit.name, _lock=Mock(), _idle=Mock(), _state=Mock(), _systemctl=Mock()
        )
        self.role._lock.side_effect = lambda path: nullcontext()
        self.role._state.return_value = "compute"
        self.pin = self.code.pin(self.home)

    def set_lease(self, expiry):
        (self.agent / "profile").write_text("test " + str(expiry))
        self.marker.write_text(
            json.dumps(
                dict(
                    agent_expires=expiry,
                    binding="test",
                    unit_sha256=hashlib.sha256(self.unit.read_bytes()).hexdigest(),
                )
            )
        )
        for directory, _, names in os.walk(self.home):
            for name in names:
                (Path(directory) / name).chmod(0o600)

    def resume(self):
        return self.code.resume(self.home, self.pin, self.worker, self.role)

    def test_only_valid_reservation_starts_and_no_enable(self):
        self.assertTrue(self.resume())
        self.assertEqual(self.role._lock.call_count, 3)
        self.role._systemctl.assert_called_once_with("start")

    def test_changed_registration_or_busy_model_never_starts(self):
        for state in ("ai", "failed"):
            self.role._state.return_value = state
            self.assertFalse(self.resume())
        self.role._state.return_value = "compute"
        self.worker.model_active.return_value = True
        self.assertFalse(self.resume())
        self.worker.model_active.return_value = False
        (self.agent / "worker.py").write_text("changed")
        self.assertFalse(self.resume())
        self.role._systemctl.assert_not_called()

    def test_expiry_or_compute_handoff_never_starts(self):
        self.set_lease(1)
        with self.assertRaises(ValueError):
            self.resume()
        self.marker.unlink()
        with self.assertRaises(FileNotFoundError):
            self.resume()
        self.role._systemctl.assert_not_called()

    def test_changed_unit_and_links_rejected(self):
        self.unit.write_text(self.code.START + "\nExecStartPost=other")
        self.set_lease(int(time.time()) + 90)
        with self.assertRaises(ValueError):
            self.resume()
        src = self.agent / "worker.py"
        src.unlink()
        src.symlink_to(self.compute / "worker.py")
        with self.assertRaises(ValueError):
            self.resume()
        self.role._systemctl.assert_not_called()
