"""Synthetic GPU staging protocol. All process launches, socket traffic and devices are fakes."""

import hashlib
import importlib.util
import io
import json
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

PROJECT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, PROJECT / path)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", list(sys.path)):
        spec.loader.exec_module(module)
    return module


stage = load("gpu_stage", "deploy/compute/gpu_stage.py")
cli = load("compute_gpu_sample", "scripts/compute_gpu_sample.py")
TOKEN = "ce" * 32
NOW = 1800000000
TARGET = "sample@192.168.1.8"
CODE = b"# synthetic benchmark, never executed\n"
PAYLOAD = {name: b"fake-" + name.encode() for name in stage.FILES}
WILD = b"synthetic executable"
VALID = {"hashes_per_second": 11000.0, "elapsed_s": 10.1, "peak_gpu_c": 60.0, "min_free_mib": 512}


def signature(data):
    return len(data), hashlib.sha256(data).hexdigest()


class StageTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / ".local/share/jarvis-compute"
        self.root.mkdir(mode=0o700, parents=True)
        self.run_dir = self.root / "run"
        self.run_dir.mkdir(mode=0o700)
        self.permit = self.root / "permit.json"
        self.permit.touch(mode=0o600)
        self.grant()
        self.files = {name: signature(value) for name, value in PAYLOAD.items()}
        self.enterContext(patch.object(stage, "FILES", self.files))
        self.enterContext(patch.object(cli, "FILES", self.files))
        self.enterContext(patch.object(stage.Path, "home", return_value=self.home))
        self.enterContext(patch.object(stage.os, "geteuid", return_value=1000))
        self.launch = self.enterContext(patch.object(subprocess, "Popen"))
        self.stop = self.enterContext(patch.object(subprocess, "run"))
        self.select = self.enterContext(
            patch.object(stage.select, "select", return_value=([], [], []))
        )
        self.exchange = self.enterContext(patch.object(cli.nodes, "exchange"))
        self.clock = Mock()
        self.clock.time.return_value = NOW
        self.clock.monotonic.return_value = 10
        for module in stage, cli:
            self.enterContext(patch.object(module, "time", self.clock))

    def grant(self, **fields):
        grant = dict(token=TOKEN, expires=NOW + 360, profiles=["compression", "gpu-copy"])
        self.permit.write_text(json.dumps({**grant, **fields}))

    def packet(self, **fields):
        length, digest = signature(CODE)
        header = json.dumps({"token": TOKEN, "length": length, "digest": digest, **fields}).encode()
        return io.BytesIO(header + b"\n" + CODE + b"".join(PAYLOAD.values()))

    def child(self, data, code=0):
        child = MagicMock()
        child.poll.return_value = code
        child.returncode = code
        child.stdout = io.BytesIO(data)
        self.launch.return_value.__enter__.return_value = child
        return child

    def assert_clean(self):
        self.assertFalse(list(self.run_dir.glob("cuda-*")))

    def test_private_staging_and_round_trip(self):
        (self.home / "gpu_benchmark.py").write_bytes(CODE)
        for name, data in PAYLOAD.items():
            (self.home / name).write_bytes(data)
        with patch.object(cli, "DEPLOY", self.home):
            raw = b"".join(cli.chunks(TOKEN, self.home))
        self.assertEqual(raw, self.packet().getvalue())

        def check(root, token, folder, source):
            self.assertEqual((root, token, folder.parent), (self.root, TOKEN, self.run_dir))
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
            self.assertEqual(source.read(), b"")
            regular = {"gpu_benchmark.py": CODE, **PAYLOAD}
            aliases = {
                "libnvrtc.so": "libnvrtc.so.12.9.86",
                "libnvrtc.so.12": "libnvrtc.so.12.9.86",
                "libnvrtc-builtins.so": "libnvrtc-builtins.so.12.9.86",
                "libnvrtc-builtins.so.12.9": "libnvrtc-builtins.so.12.9.86",
            }
            self.assertEqual({p.name for p in folder.iterdir()}, regular.keys() | aliases.keys())
            for name, data in regular.items():
                file = folder / name
                self.assertFalse(file.is_symlink())
                self.assertEqual(file.read_bytes(), data)
                mode = 0o500 if name == "quantus-miner" else 0o400
                self.assertEqual(stat.S_IMODE(file.stat().st_mode), mode)
            for alias, target in aliases.items():
                self.assertEqual((folder / alias).readlink(), Path(target))
            self.assertEqual(stage.main(self.packet()), {"error": "busy"})
            return VALID

        with patch.object(stage, "run", side_effect=check):
            self.assertEqual(stage.main(io.BytesIO(raw)), VALID)
        self.assert_clean()
        self.launch.assert_not_called()

    def test_bad_payload_or_script_never_runs(self):
        raw = self.packet().getvalue()
        for body in (
            raw[:-1],
            raw[:-1] + b"!",
            self.packet(length=True).read(),
            self.packet(length=65537).read(),
            self.packet(digest="wrong").read(),
        ):
            with self.subTest(size=len(body)), self.assertRaises(ValueError):
                stage.main(io.BytesIO(body))
            self.assert_clean()
        self.launch.assert_not_called()

    def test_grant_rejection(self):
        for fields in (
            {"token": "dd" * 32},
            {"expires": NOW + 36},
            {"expires": True},
            {"profiles": []},
            {"profiles": ["compression"]},
            {"profiles": "gpu-copy"},
            {"profiles": ["gpu-copy"]},
            {"profiles": ["compression", "gpu-copy", "gpu-copy"]},
            {"extra": 1},
        ):
            with self.subTest(fields=fields):
                self.grant(**fields)
                with self.assertRaises(ValueError):
                    stage.main(self.packet())
        self.grant()
        self.permit.chmod(0o644)
        with self.assertRaises(ValueError):
            stage.main(self.packet())
        self.permit.unlink()
        self.assertFalse(stage.allowed(self.root, TOKEN))
        self.launch.assert_not_called()
        self.assert_clean()

    def test_private_folders_and_lock(self):
        for path in self.root, self.run_dir:
            path.chmod(0o755)
            with self.assertRaises(ValueError):
                stage.main(self.packet())
            path.chmod(0o700)
        (self.run_dir / "trial.resource").symlink_to(self.permit)
        with self.assertRaises((OSError, ValueError)):
            stage.main(self.packet())
        self.assertTrue(stage.allowed(self.root, TOKEN))
        self.launch.assert_not_called()
        self.assert_clean()

    def test_systemd_limits_and_response(self):
        self.child(json.dumps(VALID).encode())
        self.assertEqual(stage.main(self.packet()), VALID)
        command = self.launch.call_args.args[0]
        self.assertEqual(command[0], "/usr/bin/systemd-run")
        self.assertTrue({"--user", "--collect", "--wait", "--pipe"}.issubset(command))
        self.assertEqual(command[-3:-1], ["/usr/bin/python3", "-I"])
        script = Path(command[-1])
        self.assertEqual(script.parent.parent, self.run_dir)
        self.assertEqual(script.name, "gpu_benchmark.py")
        self.assertNotIn(TOKEN, str(command))
        self.assertEqual(self.launch.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(self.launch.call_args.kwargs["stderr"], subprocess.DEVNULL)
        for flag in (
            "NoNewPrivileges=yes",
            "ProtectSystem=strict",
            "ProtectHome=tmpfs",
            "BindReadOnlyPaths=" + str(script.parent),
            "PrivateTmp=yes",
            "PrivateNetwork=yes",
            "MemoryMax=2048M",
            "MemorySwapMax=0",
            "CPUQuota=200%",
            "RuntimeMaxSec=32",
            "Restart=no",
            "SystemCallErrorNumber=EPERM",
            "KillMode=control-group",
            "UMask=0077",
        ):
            self.assertIn(flag, command)
        blocked = next(arg for arg in command if arg.startswith("SystemCallFilter=~"))
        denied = set(blocked.partition("~")[2].split())
        self.assertTrue({"connect", "accept", "accept4", "io_uring_setup"} <= denied)
        self.assertNotIn("socketpair", denied)
        self.assertIn("RestrictAddressFamilies=AF_UNIX", command)
        self.assert_clean()

    def test_interruption_stops_only_this_unit(self):
        self.select.return_value = ([object()], [], [])
        self.assertEqual(stage.main(self.packet()), {"error": "interrupted"})
        self.launch.assert_not_called()
        for reason in ("revoked", "cancelled", "deadline"):
            with self.subTest(reason=reason):
                self.select.return_value = ([], [], [])
                self.grant()
                child = self.child(b"", None)
                child.poll.side_effect = [None] * 6

                def cancel(*args, **kwargs):
                    if reason == "revoked":
                        self.grant(profiles=["compression"])
                    if reason == "deadline":
                        self.clock.monotonic.side_effect = [10, 47]
                    if reason == "cancelled":
                        self.select.return_value = ([object()], [], [])
                    return child

                self.launch.return_value.__enter__.side_effect = cancel
                self.assertEqual(stage.main(self.packet()), {"error": "interrupted"})
                unit = next(v for v in self.launch.call_args.args[0] if v.startswith("--unit="))
                self.assertEqual(
                    self.stop.call_args.args[0],
                    ["/usr/bin/systemctl", "--user", "stop", unit.removeprefix("--unit=")],
                )
                child.kill.assert_called_once()
                self.assert_clean()

    def test_child_failure_reports_no_diagnostics(self):
        self.child(b'{"error":"nvrtc"}', 1)
        self.assertEqual(stage.main(self.packet()), {"error": "nvrtc"})
        self.child(b'{"error":"private runtime detail"}', 1)
        self.assertEqual(stage.main(self.packet()), {"error": "isolation"})
        self.child(b"", 1)
        self.assertEqual(stage.main(self.packet()), {"error": "isolation"})
        self.assert_clean()

    def archive(self, invalid=False):
        binary = self.home / "binary"
        binary.write_bytes(PAYLOAD["quantus-miner"])
        path = self.home / "archive.tar.xz"
        with tarfile.open(path, "w:xz") as bundle:
            for name, data in PAYLOAD.items():
                if name == "quantus-miner":
                    continue
                file = tarfile.TarInfo(cli.PREFIX + name)
                file.size = len(data)
                if invalid:
                    file.type = tarfile.SYMTYPE
                    file.linkname = "../../escape"
                bundle.addfile(file, io.BytesIO(data))
            bundle.addfile(tarfile.TarInfo(cli.PREFIX + "../escape"))
        self.enterContext(patch.object(cli, "ARCHIVE", signature(path.read_bytes())))
        folder = self.home / "target"
        folder.mkdir(mode=0o700)
        return binary, path, folder

    def test_archive_only_selects_fixed_files(self):
        binary, archive, target = self.archive()
        cli.prepare(binary, archive, target)
        self.assertEqual({p.name: p.read_bytes() for p in target.iterdir()}, PAYLOAD)
        self.assertFalse((self.home / "escape").exists())
        self.launch.assert_not_called()

    def test_archive_rejects_links_and_altered_binaries(self):
        binary, archive, target = self.archive(invalid=True)
        binary.write_bytes(b"x" * binary.stat().st_size)
        with self.assertRaisesRegex(ValueError, "digest"):
            cli.prepare(binary, archive, target)
        binary.write_bytes(PAYLOAD["quantus-miner"])
        with self.assertRaisesRegex(ValueError, "Invalid runtime"):
            cli.prepare(binary, archive, target)
        self.launch.assert_not_called()

    def wild_archive(self, mode="valid"):
        path = self.home / "synthetic.tar.gz"
        with tarfile.open(path, "w:gz") as bundle:
            for name in ("wildrig-ng/start.sh", "wildrig-ng/config.json", "../escape"):
                bundle.addfile(tarfile.TarInfo(name))
            if mode != "missing":
                info = tarfile.TarInfo("wildrig-ng/wildrig-ng")
                if mode in ("symlink", "hardlink"):
                    info.type = tarfile.SYMTYPE if mode == "symlink" else tarfile.LNKTYPE
                    info.linkname = "../../escape"
                    bundle.addfile(info)
                else:
                    data = WILD[:-1] + b"!" if mode == "changed" else WILD
                    if mode == "truncated":
                        data = data[:-1]
                    info.size = len(data)
                    bundle.addfile(info, io.BytesIO(data))
                    if mode == "duplicate":
                        bundle.addfile(info, io.BytesIO(data))
        self.enterContext(patch.object(cli, "WILDRIG_ARCHIVE", signature(path.read_bytes())))
        for module in (cli, stage):
            self.enterContext(patch.object(module, "WILDRIG", signature(WILD)))
        return path

    def test_wildrig_pinned_single_binary_round_trip(self):
        archive = self.wild_archive()
        (self.home / "gpu_benchmark.py").write_bytes(CODE)
        registry = Mock(root=self.root)
        registry._current.return_value = True
        item = {"target": TARGET}
        data = (item, "stamp", {"token": TOKEN}, {"profile": "Quantus"})

        def inspect_unit(root, token, folder, source):
            self.assertEqual((root, token), (self.root, TOKEN))
            self.assertEqual(source.read(), b"")
            self.assertEqual(
                {p.name: p.read_bytes() for p in folder.iterdir()},
                {"gpu_benchmark.py": CODE, "wildrig-ng": WILD},
            )
            self.assertEqual(stat.S_IMODE((folder / "wildrig-ng").stat().st_mode), 0o500)
            self.assertFalse(any(p.is_symlink() for p in folder.iterdir()))
            self.assertEqual(stage.main(self.packet()), {"error": "busy"})
            return VALID

        def loopback(home, target, payload, current):
            self.assertEqual(home, self.root.parent)
            self.assertEqual(target, TARGET)
            self.assertTrue(current())
            return stage.main(io.BytesIO(b"".join(payload)))

        real_prepare = cli.prepare_wildrig
        with (
            patch.object(cli, "DEPLOY", self.home),
            patch.object(cli, "probe", return_value=data) as probe,
            patch.object(cli, "prepare_wildrig", wraps=real_prepare) as prepare,
            patch.object(cli, "transmit", side_effect=loopback),
            patch.object(stage, "run", side_effect=inspect_unit),
            patch.object(cli.compute_gpu, "save") as save,
        ):
            self.assertEqual(cli.run(registry, "sample", wildrig=archive), VALID)
            probe.assert_called_once_with(registry, "sample", wildrig=True)
            save.assert_called_once_with(self.root, item, "stamp", data[3], VALID, wildrig=True)
        self.assertFalse(prepare.call_args.args[1].exists())
        self.assert_clean()
        self.launch.assert_not_called()

    def test_wildrig_rejects_bad_members_and_corrupt_archive(self):
        for mode in (
            "symlink",
            "hardlink",
            "missing",
            "truncated",
            "duplicate",
            "changed",
            "tampered",
        ):
            with self.subTest(mode=mode):
                archive = self.wild_archive(mode)
                if mode == "tampered":
                    archive.write_bytes(b"X" + archive.read_bytes()[1:])
                target = self.home / mode
                target.mkdir(mode=0o700)
                with self.assertRaises(ValueError):
                    cli.prepare_wildrig(archive, target)
                self.assertFalse((self.home / "escape").exists())
        self.launch.assert_not_called()

    def test_wildrig_remote_verifies_identity_before_launch(self):
        with patch.object(stage, "WILDRIG", signature(WILD)):
            for binary in (WILD[:-1], WILD[:-1] + b"!"):
                header = self.packet(runtime="wildrig-ng").readline()
                with self.assertRaises(ValueError):
                    stage.main(io.BytesIO(header + CODE + binary))
            for fields in ({"runtime": "../wildrig-ng"}, {"runtime": False}, {"pool": "ignored"}):
                with self.assertRaises(ValueError):
                    stage.main(self.packet(**fields))
        self.launch.assert_not_called()
        self.assert_clean()

    def test_wildrig_requires_cool_gpu_and_exact_free_vram(self):
        registry = Mock(root=self.root)
        registry._read.return_value = ({"id": "sample", "profiles": ["gpu-copy"]}, "stamp")
        self.exchange.return_value = ({"telemetry": {}}, 0, 0)
        sample = dict(cpu_c=50, cpu_pct=10, ram_available_mib=6144)
        with (
            patch.object(cli.nodes, "grant", return_value={"expires": NOW + 300}),
            patch.object(cli.compute_metrics, "normalize", return_value=sample),
            patch.object(cli.compute_gpu, "readiness", return_value={"state": "available"}),
        ):
            card = dict(gpu_c=47, vram_free_mib=640)
            sample["gpus"] = [card]
            self.assertEqual(cli.probe(registry, "sample", wildrig=True)[1], "stamp")
            integrated = dict(vendor="Intel", kind="integrated", gpu_c=None)
            sample["gpus"] = [integrated, card]
            self.assertEqual(cli.probe(registry, "sample", wildrig=True)[1], "stamp")
            for cards in (
                [],
                [integrated],
                [integrated, dict(card, gpu_c=48)],
                [card, card],
                [dict(card, gpu_c=48)],
                [dict(card, gpu_c=None)],
                [dict(card, vram_free_mib=639)],
                [dict(card, vram_free_mib=None)],
            ):
                sample["gpus"] = cards
                with self.assertRaisesRegex(ValueError, "48°C"):
                    cli.probe(registry, "sample", wildrig=True)
            self.assertEqual(cli.probe(registry, "sample")[1], "stamp")
        self.launch.assert_not_called()

    def test_cli_exclusive_release_inputs(self):
        binary, nvrtc, wild = ["--binary", "binary"], ["--nvrtc", "nvrtc"], ["--wildrig", "wild"]
        with (
            patch.object(cli.os, "umask"),
            patch.object(cli.os, "getenv", return_value=str(self.home)),
            patch.object(cli.nodes, "Registry", return_value="registry"),
            patch.object(cli, "run", return_value=VALID) as run,
            patch.object(sys, "stderr", io.StringIO()),
            patch.object(sys, "stdout", io.StringIO()),
        ):
            for args in ([], binary, nvrtc, binary + wild, wild + nvrtc, binary + nvrtc + wild):
                with (
                    patch.object(sys, "argv", ["cli", "sample", *args]),
                    self.assertRaises(SystemExit),
                ):
                    cli.main()
            run.assert_not_called()
            with patch.object(sys, "argv", ["cli", "sample", *wild]):
                cli.main()
            run.assert_called_once_with("registry", "sample", None, None, wildrig=Path("wild"))
            with patch.object(sys, "argv", ["cli", "sample", *binary, *nvrtc]):
                cli.main()
            run.assert_called_with(
                "registry", "sample", Path("binary"), Path("nvrtc"), wildrig=None
            )
        self.launch.assert_not_called()

    def test_ssh_fixed_login_and_partial_send(self):
        self.child(json.dumps(VALID).encode())
        sent = bytearray()

        def partial(fd, data):
            sent.extend(data[:3])
            return len(data[:3])

        self.select.return_value = ([], [object()], [])
        with (
            patch.object(cli.os, "set_blocking"),
            patch.object(cli.os, "write", side_effect=partial),
        ):
            result = cli.transmit(self.root.parent, TARGET, [TOKEN.encode(), CODE], lambda: True)
        self.assertEqual(result, VALID)
        self.assertEqual(sent, TOKEN.encode() + CODE)
        command = self.launch.call_args.args[0]
        self.assertNotIn(TOKEN, str(command))
        self.assertIn("BatchMode=yes", " ".join(command))
        self.assertIn("StrictHostKeyChecking=yes", " ".join(command))
        self.assertIn("ForwardAgent=no", " ".join(command))
        self.assertEqual(command[-2], TARGET)
        self.assertTrue(command[-1].startswith("/usr/bin/python3 -I -c "))

    def test_transmission_cancellation_and_sanitized_errors(self):
        with self.assertRaises(ValueError):
            cli.transmit(self.root.parent, "test@203.0.113.5", [], lambda: True)
        self.launch.assert_not_called()
        with patch.object(cli.os, "set_blocking"), patch.object(cli.os, "write") as write:
            child = self.child(b"", None)
            with self.assertRaisesRegex(ValueError, "access changed"):
                cli.transmit(self.root.parent, TARGET, [b"private"], lambda: False)
            child.kill.assert_called_once()
            write.assert_not_called()
            child.stdin.close.assert_called_once()
            for output in [b'{"error":"nvrtc"}', b"unstructured private data", b"x" * 513]:
                self.child(output)
                with self.assertRaises(ValueError) as error:
                    cli.transmit(self.root.parent, TARGET, [], lambda: True)
                self.assertNotIn("private", str(error.exception))

    def test_probe_checks_before_transfer(self):
        registry = Mock(root=self.root)
        item = {"profiles": ["compression", "gpu-copy"], "id": "fixture"}
        registry._read.return_value = item, "stamp"
        self.exchange.return_value = ({"telemetry": {}}, 0, 0)
        with (
            patch.object(cli.nodes, "grant", return_value={"expires": NOW + 300}) as grant,
            patch.object(cli.compute_metrics, "normalize") as normalize,
            patch.object(cli.compute_gpu, "readiness", return_value={"state": "available"}),
        ):
            stop = self.root / "compute-stop"
            stop.touch()
            with self.assertRaises(ValueError):
                cli.probe(registry, "fixture")
            stop.unlink()
            grant.return_value = {"expires": NOW + 10}
            with self.assertRaises(ValueError):
                cli.probe(registry, "fixture")
            self.exchange.assert_not_called()
            grant.return_value = {"expires": NOW + 300}
            for change in [{"cpu_pct": 25}, {"cpu_c": None}, {"ram_available_mib": 6143}]:
                normalize.return_value = {
                    "cpu_c": 42,
                    "cpu_pct": 2,
                    "ram_available_mib": 8000,
                    **change,
                }
                with self.assertRaises(ValueError):
                    cli.probe(registry, "fixture")
            self.assertEqual(self.exchange.call_args.args[2], {"type": "telemetry"})
            self.launch.assert_not_called()

    def test_revocation_after_return_disallows_save(self):
        registry = Mock(root=self.root)
        registry._current.side_effect = [True, False]
        data = ({"target": TARGET}, "stamp", {"token": TOKEN}, {})
        with (
            patch.object(cli, "probe", return_value=data),
            patch.object(cli, "prepare"),
            patch.object(cli, "transmit", return_value=VALID),
            patch.object(cli.compute_gpu, "save") as save,
        ):
            with self.assertRaisesRegex(ValueError, "permission changed"):
                cli.run(registry, "sample", self.home / "binary", self.home / "archive")
        save.assert_not_called()
        self.launch.assert_not_called()
