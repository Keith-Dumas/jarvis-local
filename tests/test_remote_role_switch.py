"""Exercise the forced-command role switch without SSH, systemd, model or pool access."""

import fcntl
import hashlib
import importlib.util
import io
import json
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "deploy"
SPEC = importlib.util.spec_from_file_location("role_worker", SOURCE / "compute/worker.py")
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)
UNIT = "jarvis-agent.service"
WALL = 1_800_000_000
TOKEN = "da" * 32


class RoleSwitchTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = home / ".local/share/jarvis-compute"
        self.run_dir = self.root / "run"
        self.agent = self.root.parent / "jarvis-agent"
        self.unit = home / ".config/systemd/user" / UNIT
        for path in (self.root, self.run_dir, self.agent, self.agent / "run", self.unit.parent):
            path.mkdir(parents=True, mode=0o700)
        self.write(self.unit, (SOURCE / "agents" / UNIT).read_bytes())
        self.write(self.root / "role_switch.py", (SOURCE / "compute/role_switch.py").read_bytes())
        self.write(self.agent / "worker.py", b"# inert fixture")
        self.write(self.agent / "profile", f"nine {WALL + 300}\n".encode())
        self.base = dict(
            token="ad" * 32, expires=WALL + 600, profiles=["compression", "randomx", "gpu-copy"]
        )
        self.write(self.root / "permit.json", self.base)
        self.write(
            self.root / "dedicated.json",
            dict(identity=worker.identity(self.base), expires=self.base["expires"], max_threads=12),
        )
        self.grant = dict(
            binding=worker.identity(self.base),
            expires=WALL + 300,
            profile="nine",
            token=TOKEN,
            agent_expires=WALL + 300,
            unit_sha256=hashlib.sha256(self.unit.read_bytes()).hexdigest(),
        )
        self.write(self.root / "role-permit.json", self.grant)
        self.marker = self.run_dir / "ai-role.json"
        self.last = self.run_dir / "role-last.json"
        self.locks = [
            self.run_dir / "trial.guard",
            self.run_dir / "trial.resource",
            self.agent / "run/agent.lock",
        ]
        self.active = False
        self.models = False
        self.props = {}
        self.actions = []
        self.seq = 0
        self.side_effect = None
        self.enterContext(patch.object(worker, "ROOT", self.root))
        self.enterContext(patch.object(worker, "RUN", self.run_dir))
        self.enterContext(patch.object(worker, "model_active", side_effect=lambda: self.models))
        self.enterContext(patch.object(worker, "now", return_value=1000))
        self.enterContext(patch("time.time", return_value=WALL))
        self.enterContext(patch("time.time_ns", return_value=WALL * 10**9))
        self.alarm = self.enterContext(patch.object(signal, "alarm"))
        self.systemctl = self.enterContext(patch.object(subprocess, "run", side_effect=self.system))
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError("No child")))

    @staticmethod
    def write(path, data):
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        path.chmod(0o600)

    def system(self, cmd, **options):
        self.assertEqual(cmd[:2], ["/usr/bin/systemctl", "--user"])
        self.assertEqual(cmd[-1], UNIT)
        self.assertIs(options["stdin"], subprocess.DEVNULL)
        self.assertNotIn(TOKEN, repr((cmd, options)))
        self.assertLess(options["timeout"], 30)
        self.assertFalse(options.get("shell"))
        if cmd[2] == "show":
            props = {
                "Id": UNIT,
                "FragmentPath": str(self.unit),
                "UnitFileState": "disabled",
                "LoadState": "loaded",
                "NeedDaemonReload": "no",
                "DropInPaths": "",
                "ExecStart": "{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -I "
                + str(self.agent / "worker.py")
                + " serve ; ignore_errors=no ; }",
                "ActiveState": "active" if self.active else "inactive",
                "MainPID": 50 if self.active else 0,
            }
            props.update(self.props)
            return SimpleNamespace(stdout="".join(f"{k}={v}\n" for k, v in props.items()).encode())
        self.assertIn(cmd[2], ("start", "stop"))
        self.assertEqual(len(cmd), 4)
        self.actions.append(cmd[2])
        self.assertTrue(self.marker.is_file())
        self.assertTrue(self.last.is_file())
        self.assertNotIn(TOKEN, self.last.read_text() + self.marker.read_text())
        for path in self.locks:
            with path.open("r") as lock, self.assertRaises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with self.assertRaises(ValueError):
            worker.permit()
        if self.side_effect:
            self.side_effect()
        self.active = cmd[2] == "start"
        return SimpleNamespace(stdout=b"")

    def request(self, role="ai", **options):
        self.seq += 1
        body = dict(
            type="role_switch",
            token=TOKEN,
            role=role,
            nonce=f"{self.seq:032x}",
            issued=WALL * 1000 + self.seq,
        )
        body.update(options)
        return worker.request(io.BytesIO(json.dumps(body).encode() + b"\n"))

    def success(self, role):
        self.assertEqual(self.request(role), {"role": role, "nonce": f"{self.seq:032x}"})

    def test_round_trip_is_idempotent_and_interlocks_all_compute(self):
        self.success("ai")
        self.alarm.assert_called_with(30)
        self.assertEqual(self.marker.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.last.stat().st_mode & 0o777, 0o600)
        for body in (
            {"type": "telemetry"},
            {"type": "offline_trial"},
            {"type": "pool_session"},
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                worker.control(body)
        self.success("ai")
        self.success("compute")
        self.success("compute")
        self.assertEqual(self.actions, ["start", "stop"])
        self.assertFalse(self.marker.exists())
        self.assertEqual(worker.permit(), self.base)

    def test_ai_hardware_read_requires_active_role_and_grant_and_never_switches(self):
        def read(**kw):
            body = {"type": "ai_telemetry", "token": TOKEN, **kw}
            return worker.request(io.BytesIO(json.dumps(body).encode()))

        self.write(self.root / "compute_metrics.py", b"def snapshot(): return {'cpu_pct': 7}")
        with self.assertRaises(ValueError):
            read()
        self.success("ai")
        for bad in (dict(token="aa" * 32), dict(role="compute"), dict(token=self.base["token"])):
            with self.assertRaises(ValueError):
                read(**bad)
        self.assertEqual(read(), {"telemetry": {"cpu_pct": 7}})
        self.assertEqual(self.actions, ["start"])
        self.assertTrue(self.marker.is_file())
        with patch.object(worker, "telemetry", side_effect=self.marker.unlink):
            with self.assertRaises(ValueError):
                read()

    def test_tampering_and_malformed_packets_never_reach_systemd(self):
        for kwargs in [
            dict(token=self.base["token"]),
            dict(token="c" * 63),
            dict(token=None),
            dict(token="é" * 64),
            dict(nonce="A" * 32),
            dict(nonce=0),
            dict(issued=True),
            dict(issued=1.5),
            dict(role="restart"),
            dict(role=["ai"]),
            dict(command="stop"),
            dict(unit=UNIT),
        ]:
            self.assertEqual(self.request(**kwargs), {"role_error": "permission"})
        self.alarm.assert_not_called()
        self.systemctl.assert_not_called()
        self.assertFalse(self.last.exists())

    def test_permit_cannot_outlive_either_enrollment_or_be_reused(self):
        path = self.root / "role-permit.json"
        for changes in [
            dict(token=self.base["token"]),
            dict(binding="f" * 64),
            dict(profile="unknown"),
            dict(agent_expires=WALL + 301),
            dict(expires=WALL + 400),
            dict(unit_sha256="0" * 64),
            dict(expires=True),
            dict(extra="sudo"),
        ]:
            self.write(path, self.grant | changes)
            self.assertEqual(self.request(), {"role_error": "permission"})
        self.write(path, self.grant | dict(agent_expires=WALL, expires=WALL))
        self.assertEqual(self.request(), {"role_error": "expired"})
        self.write(path, self.grant)
        self.write(self.root / "permit.json", self.base | dict(expires=WALL))
        self.assertEqual(self.request(), {"role_error": "expired"})
        self.systemctl.assert_not_called()

    def test_detects_changed_profile_dedication_and_unit(self):
        for path in (
            self.root / "dedicated.json",
            self.agent / "profile",
            self.agent / "worker.py",
            self.unit,
            self.root / "role-permit.json",
        ):
            with self.subTest(path=path.name):
                path.chmod(0o644)
                self.assertEqual(self.request(), {"role_error": "permission"})
                path.chmod(0o600)
        self.write(self.agent / "profile", f"cpu {WALL + 300}".encode())
        self.assertEqual(self.request(), {"role_error": "permission"})
        self.write(self.agent / "profile", f"nine {WALL + 300}".encode())
        self.write(self.unit, self.unit.read_bytes() + b"\nExecStop=/bin/false\n")
        self.assertEqual(self.request(), {"role_error": "permission"})
        self.write(
            self.root / "role-permit.json",
            self.grant | dict(unit_sha256=hashlib.sha256(self.unit.read_bytes()).hexdigest()),
        )
        self.assertEqual(self.request(), {"role_error": "permission"})
        self.systemctl.assert_not_called()

    def test_service_must_be_the_expected_disabled_unit(self):
        for key, value in [
            ("UnitFileState", "enabled"),
            ("NeedDaemonReload", "yes"),
            ("DropInPaths", "unexpected.conf"),
            ("LoadState", "not-found"),
            ("FragmentPath", "/other"),
            ("Id", "other.service"),
            ("ExecStart", "other"),
        ]:
            self.props = {key: value}
            self.assertEqual(self.request(), {"role_error": "permission"})
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.actions, [])

    def test_blocks_each_lock_and_queued_trial_without_stopping(self):
        for path in self.locks:
            path.touch(mode=0o600)
            with path.open() as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(self.request(), {"role_error": "busy"})
        trial = self.run_dir / "trial.json"
        self.write(trial, dict(state="starting", profile="compression", start=998))
        self.assertEqual(self.request(), {"role_error": "busy"})
        self.systemctl.assert_not_called()
        self.write(trial, dict(state="starting", profile="compression", start=800))
        self.success("ai")
        with self.locks[-1].open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.request("compute"), {"role_error": "busy"})
        self.assertEqual(self.actions, ["start"])

    def test_never_stops_an_unowned_service_or_coexists_with_an_unrelated_model(self):
        self.active = True
        self.assertEqual(self.request("compute"), {"role_error": "busy"})
        self.active = False
        self.models = True
        self.assertEqual(self.request(), {"role_error": "busy"})
        self.assertEqual(self.actions, [])
        self.models = False
        self.success("ai")
        self.models = True
        self.assertEqual(self.request("compute"), {"role_error": "busy"})
        self.assertTrue(self.marker.exists())
        self.models = False
        self.success("compute")
        self.assertEqual(self.actions, ["start", "stop"])

    def test_replay_and_staleness(self):
        for issued in (WALL * 1000 - 15001, WALL * 1000 + 15001):
            self.assertEqual(self.request(issued=issued), {"role_error": "stale"})
        self.systemctl.assert_not_called()
        self.success("ai")
        last = json.loads(self.last.read_bytes())
        for options in (last, dict(issued=last["issued"] - 1), dict(nonce=last["nonce"])):
            self.assertEqual(self.request("compute", **options), {"role_error": "stale"})
        self.assertEqual(self.actions, ["start"])

    def test_corrupt_replay_state_never_reopens_a_switch(self):
        for record in (None, {}, {"issued": False, "nonce": "a" * 32}, {"issued": 1, "nonce": ""}):
            self.write(self.last, record)
            self.assertEqual(self.request(), {"role_error": "permission"})
        self.systemctl.assert_not_called()

    def test_revocation_during_stop_keeps_compute_blocked(self):
        self.success("ai")
        self.side_effect = (self.root / "role-permit.json").unlink
        self.assertEqual(self.request("compute"), {"role_error": "permission"})
        self.assertTrue(self.marker.exists())
        self.assertFalse(self.active)
        with self.assertRaises(ValueError):
            worker.permit()

    def test_interrupted_stop_requires_an_inactive_unit(self):
        self.success("ai")
        self.side_effect = lambda: self.props.update(ActiveState="deactivating")
        self.assertEqual(self.request("compute"), {"role_error": "busy"})
        self.assertTrue(self.marker.exists())
        self.props.clear()
        self.success("compute")
        self.assertFalse(self.marker.exists())

    def test_lost_confirmation_or_restart_is_recoverable(self):
        def fail():
            raise subprocess.TimeoutExpired("synthetic", 3)

        self.side_effect = fail
        self.assertEqual(self.request(), {"role_error": "service"})
        self.assertTrue(self.marker.exists())
        self.assertEqual(self.request(nonce=f"{1:032x}"), {"role_error": "stale"})
        self.side_effect = None
        self.success("ai")
        self.active = False
        self.success("ai")
        self.side_effect = fail
        self.assertEqual(self.request("compute"), {"role_error": "service"})
        self.assertTrue(self.marker.exists())
        self.side_effect = None
        self.success("compute")
        self.assertFalse(self.marker.exists())

    def test_invalid_markers_and_replaced_locks_fail_closed(self):
        self.marker.symlink_to("missing")
        with self.assertRaises(ValueError):
            worker.permit()
        self.assertEqual(self.request(), {"role_error": "permission"})
        self.marker.unlink()
        self.locks[0].unlink()
        self.locks[0].symlink_to("missing")
        self.assertEqual(self.request(), {"role_error": "permission"})
        self.assertFalse((self.run_dir / "missing").exists())
        self.systemctl.assert_not_called()
