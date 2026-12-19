"""Synthetic Linux topology, battery, sensors and JARVIS activity only."""

import fcntl
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import compute_spare_guard as guard


class HostChecks(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sys, self.proc = self.root / "sys", self.root / "proc"
        self.enterContext(patch.multiple(guard, _SYS=self.sys, _PROC=self.proc))
        self.affinity = self.enterContext(
            patch.object(guard.os, "sched_getaffinity", create=True, return_value=set(range(16)))
        )

    @staticmethod
    def put(path, value):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(f"{value}\n")
        return path


class EfficiencyTests(HostChecks):
    def setUp(self):
        super().setUp()
        self.vendor = self.put(self.proc / "cpuinfo", "processor: 0\nvendor_id : GenuineIntel")
        self.cpus = self.sys / "devices/system/cpu"
        self.online = self.put(self.cpus / "online", "0-15")
        self.fast = self.put(self.sys / "devices/cpu_core/cpus", "0-7")
        self.small = self.put(self.sys / "devices/cpu_atom/cpus", "8-15")
        for core in range(16):
            self.frequency(core, 4_500_000 if core < 8 else 3_300_000)

    def frequency(self, core, value):
        return self.put(self.cpus / f"cpu{core}/cpufreq/cpuinfo_max_freq", value)

    def test_allowed_online_and_verified_only(self):
        self.assertEqual(guard.efficiency_cpus(), tuple(range(8, 16)))
        self.affinity.return_value = {0, 1, 8, 10, 12, 13, 14}
        self.put(self.online, "0-7,9-12,15")
        self.assertEqual(guard.efficiency_cpus(), (10, 12))
        self.affinity.return_value = {0, 1}
        self.assertEqual(guard.efficiency_cpus(), ())
        self.affinity.side_effect = PermissionError()
        self.assertEqual(guard.efficiency_cpus(), ())

    def test_nonsequential_cores_and_eight_cpu_cap(self):
        self.put(self.small, "0,4,8-15")
        self.put(self.fast, "1-3,5-7")
        for core in (0, 4):
            self.frequency(core, 3_300_000)
        self.assertEqual(guard.efficiency_cpus(), (0, 4, 8, 9, 10, 11, 12, 13))

    def test_no_guessing_on_unsupported_or_missing_topology(self):
        for path, invalid in (
            (self.vendor, "vendor_id : AuthenticAMD"),
            (self.fast, "0-8"),
            (self.small, "9-15"),
            (self.small, "15-8"),
            (self.small, "8-15,14"),
            (self.small, "8-655350000"),
            (self.online, "8-15"),
            (self.online, "0-15,"),
        ):
            before = path.read_bytes()
            with self.subTest(file=path.name, invalid=invalid):
                self.put(path, invalid)
                self.assertEqual(guard.efficiency_cpus(), ())
            path.write_bytes(before)
        self.small.unlink()
        self.assertEqual(guard.efficiency_cpus(), ())

    def test_ambiguous_or_missing_hw_limits_are_unsupported(self):
        for value in (0, -1, "3GHz", 4_500_000, 5_000_000):
            with self.subTest(value=value):
                self.frequency(11, value)
                self.assertEqual(guard.efficiency_cpus(), ())
        self.frequency(11, 3_300_000).unlink()
        self.assertEqual(guard.efficiency_cpus(), ())


class GuardTests(HostChecks):
    def setUp(self):
        super().setUp()
        self.power = self.sys / "class/power_supply"
        self.put(self.power / "AC/type", "Mains")
        self.ac = self.put(self.power / "AC/online", "1")
        self.put(self.power / "BAT0/type", "Battery")
        self.status = self.put(self.power / "BAT0/status", "Not charging")
        chip = self.sys / "class/hwmon/hwmon2"
        self.chip = self.put(chip / "name", "coretemp")
        self.put(chip / "temp1_input", 48_000)
        self.temp = self.put(chip / "temp4_input", 64_999)
        self.put(chip / "temp4_crit", 95_000)
        self.put(chip.parent / "hwmon3/name", "nvme")
        self.put(chip.parent / "hwmon3/temp1_input", 85_000)
        self.memory = self.put(self.proc / "meminfo", "MemAvailable:   10485760 kB")
        self.path = self.root / "test database ?.sqlite3"
        self.lock = self.root / (self.path.name + ".agent.lock")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE background_jobs (status TEXT)")
        self.app = SimpleNamespace(
            active=None,
            loading=None,
            team=SimpleNamespace(running=None),
            learning=SimpleNamespace(worker=None, job=None),
            imports=SimpleNamespace(progress={}),
            import_thread=None,
            upload_lock=threading.Lock(),
            instagram_exports=SimpleNamespace(job={"status": "idle"}),
            agent=SimpleNamespace(settings=SimpleNamespace(database=self.path)),
        )

    def test_idle_is_safe_without_creating_model_lock(self):
        for value in ("Not charging", "Full", "Charging"):
            self.put(self.status, value)
            self.assertEqual(guard.check(self.app, initial=True), "")
            self.assertEqual(guard.check(self.app), "")
        self.assertFalse(self.lock.exists())

    def test_ac_online_and_no_discharging_battery_are_both_required(self):
        for ac, battery in (("0", "Full"), ("2", "Full"), ("1", "Discharging"), ("1", "Unknown")):
            with self.subTest(ac=ac, battery=battery):
                self.put(self.ac, ac)
                self.put(self.status, battery)
                self.assertTrue(guard.check(self.app))
        self.put(self.status, "Full")
        self.put(self.power / "BAT1/type", "Battery")
        self.put(self.power / "BAT1/status", "Discharging")
        self.assertTrue(guard.check(self.app))
        self.put(self.power / "BAT1/scope", "Device")
        self.assertEqual(guard.check(self.app), "")
        self.ac.unlink()
        self.assertTrue(guard.check(self.app))

    def test_hottest_core_and_strict_thresholds(self):
        for value in (65_000, 74_999):
            self.put(self.temp, value)
            self.assertTrue(guard.check(self.app, initial=True))
            self.assertEqual(guard.check(self.app), "")
        for value in (75_000, 85_000, 0, -1, "N/A", "SECRET"):
            self.put(self.temp, value)
            reason = guard.check(self.app)
            self.assertTrue(reason)
            self.assertNotIn("SECRET", reason)
        self.put(self.temp, 40_000)
        self.put(self.chip, "not a CPU")
        self.assertTrue(guard.check(self.app))

    def test_available_memory_excludes_cached_or_free_only_values(self):
        for value in (
            "MemAvailable: 10485759 kB",
            "MemFree: 40000000 kB",
            "MemAvailable: 14000000 bytes",
            "MemAvailable: 12.8 GB",
        ):
            self.put(self.memory, value)
            self.assertTrue(guard.check(self.app))
        self.memory.unlink()
        self.assertTrue(guard.check(self.app))

    def test_active_and_queued_work_preempt_cpu_trial(self):
        busy_thread = SimpleNamespace(is_alive=lambda: True)
        for target, key, value in (
            (self.app, "active", "SECRET"),
            (self.app, "loading", "SECRET"),
            (self.app.team, "running", {}),
            (self.app.learning, "job", {"state": "running"}),
            (self.app.learning, "worker", busy_thread),
            (self.app.imports, "progress", {"filename": "SECRET"}),
            (self.app, "import_thread", busy_thread),
            (self.app.instagram_exports, "job", {"status": "running"}),
        ):
            with self.subTest(key=key), patch.object(target, key, value):
                self.assertEqual(guard.check(self.app), guard._BUSY)
        with self.app.upload_lock:
            self.assertEqual(guard.check(self.app), guard._BUSY)
        self.assertEqual(guard.check(self.app), "")

    def test_background_status_only_and_no_database_creation(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO background_jobs VALUES ('queued')")
            for state in ("queued", "running", "paused", "complete"):
                db.execute("UPDATE background_jobs SET status=?", (state,))
                db.commit()
                self.assertEqual(bool(guard.check(self.app)), state in ("queued", "running"))
        self.path.unlink()
        self.assertTrue(guard.check(self.app))
        self.assertFalse(self.path.exists())

    def test_inference_lock_is_nonblocking_and_released_immediately(self):
        with self.lock.open("wb") as busy:
            fcntl.flock(busy, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(guard.check(self.app), guard._BUSY)
            fcntl.flock(busy, fcntl.LOCK_UN)
            self.assertEqual(guard.check(self.app), "")
            fcntl.flock(busy, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_unknown_app_or_untrusted_lock_is_never_treated_as_idle(self):
        self.assertTrue(guard.check(None))
        self.lock.symlink_to(self.path)
        self.assertEqual(guard.check(self.app), guard._UNKNOWN)
