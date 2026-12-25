"""Disposable hardware, keys, registrations and bridge responses. No SSH or models."""

import base64
import hashlib
import importlib.util
import json
import sys
import tempfile
import threading
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import agent_nodes as nodes

KIT = Path(__file__).resolve().parents[1] / "deploy/agents"


def script(name):
    spec = importlib.util.spec_from_file_location(name, KIT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


preflight, prepare, check_key, worker = map(script, ("preflight", "prepare", "check_key", "worker"))
BLOB = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes(32)
PUBLIC = "ssh-ed25519 " + base64.b64encode(BLOB).decode() + " ignored comment"
TARGET = "fixture@192.168.1.123"


class KitTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.expires = int(time.time()) + 3600
        self.enterContext(
            patch.object(nodes.subprocess, "Popen", side_effect=AssertionError("No SSH"))
        )

    def test_synthetic_preflight_reports_common_flags_and_degrades_on_missing_fields(self):
        proc = self.root / "proc"
        proc.mkdir()
        pci = self.root / "sys/bus/pci/devices/display"
        pci.mkdir(parents=True)
        (pci / "class").write_text("0x030000")
        (pci / "vendor").write_text("0x8086")
        (pci / "driver").symlink_to("../../drivers/i915")
        flags = " ".join(sorted(preflight.FEATURES))
        cpu = proc / "cpuinfo"
        cpu.write_text(f"model name : synthetic\nflags : {flags}\nflags : {flags}\n")
        memory = proc / "meminfo"
        memory.write_text("MemTotal: 33554432 kB\nMemAvailable: 16777216 kB\n")
        with patch.object(
            preflight.shutil, "disk_usage", return_value=SimpleNamespace(free=16 << 30)
        ):
            report = preflight.report(self.root, self.root, "x86_64", 4)
        self.assertEqual(report["review"], [])
        self.assertEqual(report["available_mib"], 16384)
        self.assertEqual(report["pci_display_controllers"][0]["driver"], "i915")
        self.assertFalse((self.root / ".local").exists())
        cpu.write_text(f"flags : {flags}\nflags : avx\n")
        memory.write_text("MemAvailable: unknown\n")
        with patch.object(preflight.shutil, "disk_usage", side_effect=OSError):
            report = preflight.report(self.root, self.root, "x86_64", 2)
        self.assertIn("fma", report["missing_or_unknown"])
        self.assertIsNone(report["available_mib"])
        self.assertEqual(len(report["review"]), 4)

    def test_document_profile_on_an_eight_gib_pc_and_module_privacy(self):
        proc = self.root / "proc"
        proc.mkdir()
        (proc / "meminfo").write_text("MemTotal: 8388608 kB\nMemAvailable: 6291456 kB\n")
        db = self.root / "run/udev/data/+dmi:id"
        db.parent.mkdir(parents=True)
        db.write_text(
            "E:MEMORY_DEVICE_0_SIZE=8589934592\n"
            "E:MEMORY_DEVICE_0_CONFIGURED_SPEED_MTS=2133\n"
            "E:MEMORY_DEVICE_0_SPEED_MTS=2666\n"
            "E:MEMORY_DEVICE_0_SERIAL_NUMBER=private-example\n"
            "E:MEMORY_DEVICE_1_SIZE=0\nE:MEMORY_DEVICE_2_SIZE=oops\n"
        )
        with patch.object(
            preflight.shutil, "disk_usage", return_value=SimpleNamespace(free=256 << 20)
        ):
            doc = preflight.report(self.root, self.root, "x86_64", 4, "documents")
            gpu = preflight.report(self.root, self.root, "x86_64", 4, "nine")
            self.assertEqual(doc["review"], [])
            self.assertEqual(
                doc["memory_modules"],
                [dict(slot_index=0, size_mib=8192, configured_mt_s=2133, reported_mt_s=2666)],
            )
            self.assertNotIn("private-example", str(doc))
            self.assertTrue(any("NVIDIA" in v for v in gpu["review"]))
            self.assertTrue(any("12 GiB" in v for v in gpu["review"]))
            db.write_text("E:MEMORY_DEVICE_0_SIZE=8589934592\nE:MEMORY_DEVICE_0_SPEED_MTS=3200")
            self.assertIsNone(preflight.memory_modules(self.root)[0]["configured_mt_s"])
            (proc / "meminfo").write_text("MemAvailable: 100 kB")
            self.assertIn(
                "512 MiB",
                preflight.report(self.root, self.root, "i686", 2, "documents")["review"][0],
            )
        self.assertFalse((self.root / ".local").exists())

    def test_worker_caps_after_memory_change_and_document_role(self):
        uid = preflight.os.getuid()
        unit = (
            self.root
            / "sys/fs/cgroup/user.slice"
            / f"user-{uid}.slice"
            / f"user@{uid}.service/app.slice/jarvis-agent.service"
        )
        unit.mkdir(parents=True)
        (unit / "memory.high").write_text(str(18 << 30))
        (unit / "memory.max").write_text(str(20 << 30))
        (unit / "memory.peak").write_text(str(5932 << 20))
        (unit / "memory.swap.max").write_text("0")
        (unit / "memory.events").write_text("oom 0\noom_kill 0\n")
        (self.root / "proc").mkdir()
        (self.root / "proc/meminfo").write_text("MemTotal: 7484416 kB\nMemAvailable: 6144000 kB")
        reported = preflight.report(self.root, self.root, "x86_64", 12, "nine")
        (limits,) = reported["active_worker_limits"]
        self.assertEqual(
            limits,
            dict(
                scope="user",
                current_mib=None,
                peak_mib=5932,
                high_mib=18432,
                max_mib=20480,
                swap_max_mib=0,
                oom_kills=0,
            ),
        )
        self.assertTrue(any("role binding" in msg for msg in reported["review"]))
        self.assertFalse(preflight.review_limits([limits], 23600))
        doc = preflight.report(self.root, self.root, "x86_64", 12, "documents")
        self.assertFalse(doc["active_worker_limits"])
        self.assertFalse(any("AI service" in msg for msg in doc["review"]))

    def test_optiplex_memory_limits_after_upgrade(self):
        system = self.root / "sys/fs/cgroup/system.slice"
        group = system / "jarvis-optiplex.service"
        group.mkdir(parents=True)
        (group / "memory.high").write_text(str(24 << 30))
        (group / "memory.max").write_text(str(26 << 30))
        (group / "memory.swap.max").write_text("0")
        (group / "memory.events").write_text("oom_kill 0")
        (system / "unrelated.service").mkdir()
        (limits,) = preflight.service_memory(self.root)
        self.assertEqual(limits["scope"], "OptiPlex system")
        self.assertEqual(limits["high_mib"], 24576)
        self.assertEqual(limits["max_mib"], 26624)
        self.assertEqual(limits["swap_max_mib"], 0)
        self.assertFalse(preflight.review_limits([limits], 30951))
        self.assertIn("OptiPlex", preflight.review_limits([limits], 15359)[0])
        (system / "jarvis-agent.service").mkdir()
        self.assertEqual(len(preflight.service_memory(self.root)), 2)

    def test_cgroup_unknowns_do_not_look_like_safe_limits(self):
        unit = self.root / "sys/fs/cgroup/system.slice/jarvis-agent.service"
        unit.mkdir(parents=True)
        (unit / "memory.max").write_text("max")
        (unit / "memory.current").write_text("invalid")
        (unit / "memory.events").write_text("oom_kill 1\noom_group_kill 0\n")
        units = preflight.service_memory(self.root)
        self.assertEqual(units[0]["scope"], "system")
        self.assertEqual(units[0]["max_mib"], "max")
        self.assertIsNone(units[0]["current_mib"])
        self.assertEqual(len(preflight.review_limits(units, 15000)), 2)
        (unit / "memory.max").unlink()
        self.assertIn(
            "unreadable", preflight.review_limits(preflight.service_memory(self.root), 15000)[0]
        )

    def test_stage_keeps_private_material_out_of_worker_and_refuses_overwrite(self):
        bundle = self.root / "bundle"
        files = prepare.contents("dell", TARGET, self.expires, PUBLIC)
        prepare.stage(bundle, files)
        with self.assertRaises(FileExistsError):
            prepare.stage(bundle, files)
        remote = bundle / "worker"
        self.assertEqual((bundle.stat().st_mode & 0o777), 0o700)
        self.assertEqual((remote / "profile").read_text().strip(), f"cpu {self.expires}")
        self.assertEqual((remote / "worker.py").read_bytes(), (KIT / "worker.py").read_bytes())
        self.assertFalse(list(bundle.rglob("*.key")))
        self.assertFalse(list(remote.glob("*.json")))
        manifest = json.loads((bundle / "deployment.manifest.json").read_text())
        self.assertEqual(manifest["laptop_registry_files"], ["dell.key", "dell.json"])
        self.assertEqual(manifest["state"], "planned")
        self.assertTrue(manifest["worker_key"].startswith("SHA256:"))
        self.assertNotIn(PUBLIC, str(manifest))
        for line in (remote / "SHA256SUMS").read_text().splitlines():
            digest, path = line.split()
            self.assertEqual(digest, hashlib.sha256((remote / path).read_bytes()).hexdigest())
        auth = files["worker/authorized_key"]
        expiry = datetime.fromtimestamp(self.expires, UTC).strftime("%Y%m%d%H%M%SZ")
        self.assertTrue(auth.startswith(f'restrict,expiry-time="{expiry}",command="'.encode()))
        self.assertIn(b'worker.py\\" request"', auth)
        self.assertNotIn(b"ignored", auth)
        with patch.object(worker, "ROOT", remote):
            self.assertEqual(worker.config(), ("cpu", self.expires))
        self.assertEqual(worker.PROFILES["cpu"][:2], (nodes.PROFILES["cpu"], 0))

    def test_cli_profiles_match_registration_runtime_and_health(self):
        public = self.root / "fixture.pub"
        public.write_text(PUBLIC)
        deadline = datetime.fromtimestamp(self.expires, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        for options, profile, device, layers in [
            ([], "cpu", "none", "0"),
            (["--profile", "cpu"], "cpu", "none", "0"),
            (["--profile", "nine"], "nine", "CUDA0", "99"),
            (["--profile", "qwen4-35-iq3"], "qwen4-35-iq3", "CUDA0", "99"),
            (["--profile", "tiny2"], "tiny2", "none", "0"),
            (["--profile", "tiny4"], "tiny4", "none", "0"),
            (["--profile", "horizon"], "horizon", "none", "0"),
            (["--profile", "horizon-heretic"], "horizon-heretic", "none", "0"),
            (["--profile", "horizon7-heretic"], "horizon7-heretic", "none", "0"),
            (["--profile", "gemma12-heretic"], "gemma12-heretic", "none", "0"),
            (["--profile", "qwen4-35-iq4-cpu"], "qwen4-35-iq4-cpu", "none", "0"),
            (["--profile", "cascade30-heretic"], "cascade30-heretic", "none", "0"),
        ]:
            with self.subTest(options=options):
                bundle = self.root / ("explicit-" + profile if options else "default")
                argv = [
                    "prepare.py",
                    "--id",
                    "worker1",
                    "--target",
                    TARGET,
                    "--until",
                    deadline,
                    "--public-key",
                    str(public),
                    "--out",
                    str(bundle),
                    *options,
                ]
                with (
                    patch.object(sys, "argv", argv),
                    patch.object(prepare.os, "umask"),
                    patch("builtins.print"),
                ):
                    prepare.main()
                remote = bundle / "worker"
                registration = json.loads((bundle / "worker1.json").read_text())
                manifest = json.loads((bundle / "deployment.manifest.json").read_text())
                self.assertEqual(manifest["registration"], registration)
                self.assertEqual(registration["profile"], profile)
                self.assertFalse(registration["enabled"])
                self.assertEqual((remote / "profile").read_text(), f"{profile} {self.expires}\n")
                if profile in ("horizon-heretic", "horizon7-heretic"):
                    (remote / "models").mkdir(exist_ok=True)
                    (remote / "models/horizon.jinja").write_bytes(b"synthetic")
                with (
                    patch.object(
                        worker, "HORIZON_TEMPLATE_SHA256", hashlib.sha256(b"synthetic").hexdigest()
                    ),
                    patch.object(worker, "ROOT", remote),
                    patch.object(worker, "SOCKET", remote / "model.sock"),
                    patch.object(worker, "call", return_value={"status": "ok"}),
                    patch.object(worker.subprocess, "Popen") as launch,
                ):
                    health = worker.answer({"type": "health"})
                    self.assertEqual(health["profile"], registration["profile"])
                    self.assertEqual(health["model"], nodes.PROFILES[profile])
                    self.assertEqual(health["expires"], registration["expires"])
                    launch.return_value.poll.return_value = None
                    with patch.object(
                        worker.time, "time", side_effect=[self.expires - 1, self.expires]
                    ):
                        worker.serve()
                    args = launch.call_args.args[0]
                    if profile in ("horizon-heretic", "horizon7-heretic"):
                        self.assertIn(
                            "models/horizon.jinja", manifest["worker_files_under_jarvis_agent"]
                        )
                        self.assertEqual(
                            args[args.index("--chat-template-file") + 1],
                            str(remote / "models/horizon.jinja"),
                        )
                    else:
                        self.assertNotIn("--chat-template-file", args)
                    small = profile in ("tiny2", "tiny4")
                    reasoning_cpu = profile in (
                        "horizon",
                        "horizon-heretic",
                        "horizon7-heretic",
                        "gemma12-heretic",
                        "cascade30-heretic",
                        "qwen4-35-iq4-cpu",
                    )
                    weights = (
                        "models/nine.gguf"
                        if profile in ("cpu", "nine")
                        else f"models/{profile}.gguf"
                    )
                    if profile in ("qwen4-35-iq3", "qwen4-35-iq4-cpu"):
                        weights = f"models/{profile}-00001-of-00002.gguf"
                        self.assertIn(
                            f"models/{profile}-00002-of-00002.gguf",
                            manifest["worker_files_under_jarvis_agent"],
                        )
                        self.assertEqual(args[args.index("--lazy-mode") + 1], "on")
                        if profile == "qwen4-35-iq3":
                            self.assertEqual(
                                args[args.index("-ot") + 1], "per_layer_token_embd=CPU"
                            )
                            self.assertEqual(args[args.index("-ncmoe") + 1], "32")
                        else:
                            self.assertNotIn("-ot", args)
                            self.assertNotIn("-ncmoe", args)
                    else:
                        self.assertNotIn("--lazy-mode", args)
                    self.assertIn(weights, manifest["worker_files_under_jarvis_agent"])
                    self.assertEqual(args[args.index("-m") + 1], str(remote / weights))
                    self.assertEqual(args[args.index("--device") + 1], device)
                    self.assertEqual(args[args.index("-ngl") + 1], layers)
                    self.assertEqual(args[args.index("-c") + 1], "8192")
                    self.assertEqual(args[args.index("-np") + 1], "1")
                    self.assertIn("--no-cache-prompt", args)
                    self.assertIs(
                        "--no-repack" in args,
                        profile in ("gemma12-heretic", "cascade30-heretic", "qwen4-35-iq4-cpu"),
                    )
                    if reasoning_cpu:
                        self.assertEqual(args[args.index("--sleep-idle-seconds") + 1], "300")
                        self.assertEqual(args[args.index("--reasoning-budget") + 1], "256")
                    elif small:
                        self.assertEqual(args[args.index("--sleep-idle-seconds") + 1], "60")
                    else:
                        self.assertNotIn("--sleep-idle-seconds", args)
                    self.assertEqual(args[args.index("--cache-ram") + 1], "0")
                    threads = "4" if small or reasoning_cpu else "6"
                    for flag in ("-t", "--threads-batch"):
                        self.assertEqual(args[args.index(flag) + 1], threads)
                    env = launch.call_args.kwargs["env"]
                    self.assertEqual(env["OMP_NUM_THREADS"], threads)
                    self.assertEqual(env["CUDA_VISIBLE_DEVICES"], "0" if device == "CUDA0" else "")
                    self.assertEqual(
                        args[args.index("--reasoning") + 1],
                        "auto" if device == "CUDA0" or reasoning_cpu else "off",
                    )
                    expected = (
                        b"[Service]\nCPUQuota=390%\nMemoryHigh=4G\nMemoryMax=5G\n"
                        if small
                        else b"[Service]\nCPUQuota=300%\nMemoryHigh=11G\nMemoryMax=14G\n"
                    )
                    if reasoning_cpu:
                        expected = b"[Service]\nCPUQuota=390%\nMemoryHigh=7G\nMemoryMax=8G\nMemorySwapMax=0\n"
                    if profile == "horizon7-heretic":
                        expected = b"[Service]\nCPUQuota=390%\nMemoryHigh=10G\nMemoryMax=11G\nMemorySwapMax=0\n"
                    if profile == "gemma12-heretic":
                        expected = b"[Service]\nCPUQuota=390%\nMemoryHigh=10G\nMemoryMax=11520M\nMemorySwapMax=0\n"
                    if profile == "qwen4-35-iq3":
                        expected = b"[Service]\nCPUQuota=650%\nMemoryHigh=18G\nMemoryMax=20G\nMemorySwapMax=0\n"
                    if profile == "qwen4-35-iq4-cpu":
                        expected = b"[Service]\nCPUQuota=390%\nMemoryHigh=24G\nMemoryMax=26G\nMemorySwapMax=0\n"
                    if profile == "cascade30-heretic":
                        expected = b"[Service]\nCPUQuota=390%\nMemoryHigh=24G\nMemoryMax=26G\nMemorySwapMax=0\n"
                        self.assertEqual(
                            health["model"], "Nemotron Cascade 3 30B A3B Heretic Q4_0_L CPU"
                        )
                        self.assertEqual(
                            health["capabilities"],
                            ["review", "reasoning", "coding", "summarize", "text"],
                        )
                    self.assertEqual((remote / "limits.conf").read_bytes(), expected)
                    if small:
                        self.assertEqual(
                            health["model"], f"Qwen3.5 {profile[-1]}B Heretic Q4_K_M CPU"
                        )
                        self.assertNotIn(
                            "models/nine.gguf", manifest["worker_files_under_jarvis_agent"]
                        )

    def test_small_cpu_profiles_require_explicit_choice_and_headroom(self):
        proc = self.root / "proc"
        proc.mkdir()
        flags = " ".join(preflight.FEATURES)
        (proc / "cpuinfo").write_text(f"flags : {flags}\n")
        memory = proc / "meminfo"

        def review(profile, threads=4):
            return preflight.report(self.root, self.root, "x86_64", threads, profile)["review"]

        with patch.object(preflight.shutil, "disk_usage") as disk:
            for profile, gib in (
                ("tiny2", 4),
                ("tiny4", 6),
                ("horizon", 9),
                ("horizon-heretic", 9),
                ("horizon7-heretic", 13),
                ("gemma12-heretic", 13),
                ("cascade30-heretic", 29),
            ):
                with self.subTest(profile=profile):
                    disk.return_value = SimpleNamespace(free=gib << 30)
                    memory.write_text(f"MemAvailable: {gib << 20} kB\n")
                    self.assertEqual(review(profile), [])
                    if gib < 12:
                        self.assertIn("12 GiB", review("cpu")[0])
                    else:
                        self.assertEqual(review("cpu"), [])
                    self.assertIn("CPU quota", review(profile, 3)[0])
                    memory.write_text(f"MemAvailable: {(gib << 20) - 1} kB\n")
                    self.assertIn("RAM", review(profile)[0])
                    disk.return_value = SimpleNamespace(free=(gib << 30) - 1)
                    self.assertEqual(len(review(profile)), 2)
        with self.assertRaises(ValueError):
            review("tiny")

    def test_horizon_requires_a_verified_regular_template_only_for_the_community_weights(self):
        (self.root / "models").mkdir()
        path = self.root / "models/horizon.jinja"
        with patch.object(worker, "ROOT", self.root):
            self.assertEqual(worker.template_args("horizon"), [])
            with self.assertRaises(FileNotFoundError):
                worker.template_args("horizon-heretic")
            path.write_bytes(b"modified")
            with self.assertRaisesRegex(ValueError, "Unverified"):
                worker.template_args("horizon-heretic")
            file = path.rename(self.root / "other")
            path.symlink_to(file)
            with self.assertRaisesRegex(ValueError, "Invalid"):
                worker.template_args("horizon-heretic")

    def test_reasoning_cpu_counts_even_short_inputs_and_keeps_reasoning_out_of_answers(self):
        (self.root / "run").mkdir()
        msg = {"content": "ok", "role": "assistant", "reasoning_content": "private"}
        reply = {"choices": [{"finish_reason": "stop", "message": msg}]}
        count = {"object": "response.input_tokens", "input_tokens": 117}
        for profile in (
            "horizon",
            "horizon-heretic",
            "horizon7-heretic",
            "gemma12-heretic",
            "cascade30-heretic",
        ):
            (self.root / "profile").write_text(f"{profile} {self.expires}")
            for limit in (319, 320, 8192):
                with (
                    self.subTest(profile=profile, limit=limit),
                    patch.object(worker, "ROOT", self.root),
                    patch.object(worker, "call", side_effect=[count, reply]) as call,
                ):
                    result = worker.answer({"type": "ask", "limit": limit, "prompt": "Emit ok."})
                    self.assertEqual(result["answer"], "ok")
                    self.assertNotIn("private", json.dumps(result))
                    self.assertEqual(result["prompt_tokens"], 117)
                    check, answer = call.call_args_list
                    self.assertEqual(check.args[0], worker.COUNT_PATH)
                    request = answer.args[1]
                    self.assertEqual(request["messages"], check.args[1]["messages"])
                    self.assertIs(request["chat_template_kwargs"]["enable_thinking"], limit >= 320)
                    self.assertEqual(request["max_tokens"], min(limit, 8192 - 32 - 117))
            with (
                patch.object(worker, "ROOT", self.root),
                patch.object(worker, "call", return_value={}) as call,
            ):
                self.assertEqual(
                    worker.answer({"type": "ask", "limit": 320, "prompt": "Emit ok."}),
                    {"error": "context_limit"},
                )
                call.assert_called_once()

    def test_horizon_template_extraction_checks_both_hashes_and_never_overwrites(self):
        import struct

        tool = script("horizon_template")
        key = b"tokenizer.chat_template"
        value = b"test template"
        gguf = self.root / "reference.gguf"
        dest = self.root / "horizon.jinja"
        gguf.write_bytes(
            struct.pack("<Q", len(key)) + key + struct.pack("<IQ", 8, len(value)) + value
        )
        with self.assertRaisesRegex(ValueError, "reference"):
            tool.extract(gguf, dest)
        with patch.object(tool, "MODEL_SHA256", hashlib.sha256(gguf.read_bytes()).hexdigest()):
            with self.assertRaisesRegex(ValueError, "Unexpected chat template"):
                tool.extract(gguf, dest)
            with patch.object(tool, "TEMPLATE_SHA256", hashlib.sha256(value).hexdigest()):
                tool.extract(gguf, dest)
                self.assertEqual(dest.read_bytes(), value)
                self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
                dest.write_bytes(b"keep")
                with self.assertRaises(FileExistsError):
                    tool.extract(gguf, dest)
                self.assertEqual(dest.read_bytes(), b"keep")

    def test_small_cpu_trials_no_reasoning_or_cross_task_cache(self):
        (self.root / "run").mkdir()
        answer = {"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}
        with (
            patch.object(worker, "ROOT", self.root),
            patch.object(worker, "call", return_value={"choices": [answer]}) as call,
        ):
            for profile in ("tiny2", "tiny4"):
                with self.subTest(profile=profile):
                    (self.root / "profile").write_text(f"{profile} {self.expires}")
                    result = worker.answer({"type": "ask", "limit": 1024, "prompt": "Emit ok."})
                    self.assertEqual(result["answer"], "ok")
                    request = call.call_args.args[1]
                    self.assertIs(request["chat_template_kwargs"]["enable_thinking"], False)
                    self.assertIs(request["cache_prompt"], False)
                    with patch.object(worker.time, "time", return_value=self.expires):
                        with self.assertRaises(ValueError):
                            worker.answer({"type": "health"})

    def test_small_model_health_requires_the_enrolled_size_and_profile(self):
        registry = nodes.Registry(SimpleNamespace(home=self.root))
        item = dict(
            id="small",
            label="Test PC",
            target=TARGET,
            enabled=True,
            expires=self.expires,
            profile="tiny2",
        )
        health = dict(
            version=1,
            profile="tiny2",
            model=nodes.PROFILES["tiny2"],
            expires=self.expires,
            capabilities=["review", "summarize", "text"],
            draft_tokens=8192,
        )
        with patch.object(nodes, "exchange") as exchange:
            exchange.return_value = health, 0, 0
            self.assertTrue(registry._health(item)["online"])
            for change in (
                dict(model=nodes.PROFILES["tiny4"]),
                dict(profile="tiny4"),
                dict(model=nodes.PROFILES["cpu"]),
            ):
                exchange.return_value = dict(health, **change), 0, 0
                self.assertFalse(registry._health(item)["online"])

    def test_never_stage_other_models_or_reserved_output_ids(self):
        for profile in ("coder", "dell", "gpu", "tiny", "tiny2/../tiny4", "nine\ncpu", ""):
            with self.subTest(profile=profile), self.assertRaises(ValueError):
                prepare.contents("worker1", TARGET, self.expires, PUBLIC, profile=profile)
        for name in ("local", "laptop", "auto", "iphone", "synthesis"):
            self.assertFalse(nodes.valid_name(name))
            with self.subTest(name=name), self.assertRaises(ValueError):
                prepare.contents(name, TARGET, self.expires, PUBLIC)

    def test_no_public_hosts_invalid_id_key_or_expiry(self):
        for name, target, expires, key in [
            ("local", TARGET, self.expires, PUBLIC),
            ("../dell", TARGET, self.expires, PUBLIC),
            ("dell", "fixture@203.0.113.4", self.expires, PUBLIC),
            ("dell", "fixture@10.0.0.1 -p22", self.expires, PUBLIC),
            ("dell", TARGET, 1, PUBLIC),
            ("dell", TARGET, self.expires, "ssh-ed25519 AAAA"),
            ("dell", TARGET, self.expires, PUBLIC + "\n" + PUBLIC),
        ]:
            with self.subTest(name=name, target=target), self.assertRaises(ValueError):
                prepare.contents(name, target, expires, key)

    def test_revoke_only_exact_worker_authorization_and_keep_other_lines_unchanged(self):
        expected = prepare.contents("dell", TARGET, self.expires, PUBLIC)["worker/authorized_key"]
        first, last = b"# ordinary key\nssh-ed25519 other normal\n", b"# later edit\n"
        before = first + expected + last
        check_key.verify(first + last, before, expected)
        for without, with_key in [
            (first, before),
            (first + last, before + expected),
            (before, before),
            (first + last, before.replace(b"restrict,", b"")),
            (first + last, before.replace(b"normal", b"modified")),
        ]:
            with self.assertRaises(ValueError):
                check_key.verify(without, with_key, expected)

    def test_compatible_paused_peer_other_version_expiry_and_removal(self):
        registry = nodes.Registry(SimpleNamespace(home=self.root))
        registry.root.mkdir(mode=0o700)
        self.assertEqual(registry.describe(), [])
        for name in ("dell", "legacy"):
            data = prepare.contents(name, TARGET, self.expires, PUBLIC)
            item = json.loads(data[f"{name}.json"])
            self.assertFalse(item["enabled"])
            nodes.save(registry.root, item)
            (registry.root / f"{name}.key").touch(mode=0o600)

        def fake_exchange(root, item, request, cancel, timeout):
            self.assertEqual(request, {"type": "health"})
            return (
                dict(
                    version=1 if item["id"] == "dell" else 2,
                    model=nodes.PROFILES["cpu"],
                    profile="cpu",
                    capabilities=["review"],
                    expires=self.expires,
                ),
                0,
                0,
            )

        with patch.object(nodes, "exchange", side_effect=fake_exchange) as exchange:
            self.assertFalse(any(r["online"] for r in registry.describe()))
            exchange.assert_not_called()
            for name in ("dell", "legacy"):
                registry.configure(name, True)
            rows = {row["id"]: row["online"] for row in registry.describe()}
            self.assertEqual(rows, {"dell": True, "legacy": False})
            registry.configure("dell", False)
            with self.assertRaises(ValueError):
                registry.ask("dell", "synthetic", threading.Event())
            with patch.object(nodes.time, "time", return_value=self.expires):
                with self.assertRaises(ValueError):
                    registry.configure("dell", True)
                self.assertFalse(any(r["online"] for r in registry.describe()))
            for suffix in (".json", ".key"):
                (registry.root / ("dell" + suffix)).unlink()
            self.assertEqual([r["id"] for r in registry.describe()], ["legacy"])
            with self.assertRaises(ValueError):
                registry.ask("dell", "synthetic", threading.Event())
