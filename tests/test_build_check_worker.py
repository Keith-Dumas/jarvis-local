"""Synthetic offline Python build checks. No SSH sessions, user files or live tasks."""

import base64
import importlib.util
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.workspace import Workspace

HERE = Path(__file__).resolve().parents[1] / "deploy/build_check"
SPEC = importlib.util.spec_from_file_location("_build_client", HERE / "client.py")
client = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(client)
worker = client.protocol
PYTEST = """import unittest
from utils import twice
class Examples(unittest.TestCase):
    def test_one(self):
        self.assertEqual(twice(2), 4)
"""
FILES = {"utils.py": "def twice(x): return x * 2\n", "tests/test_small.py": PYTEST}
DEMO = {"v": 1, "op": "test", "files": FILES}


class ProtocolTests(unittest.TestCase):
    def test_schema_limits_and_no_arbitrary_commands(self):
        self.assertEqual(worker.parse(json.dumps(DEMO).encode()), DEMO)
        for raw in (
            b'{"v":1,"v":1,"op":"health"}',
            b'{"v":true,"op":"health"}',
            b'{"v":1,"op":"health","files":{}}',
            b'{"v":1,"op":"compile","files":{"a.py":"","a.py":"pass"}}',
            b'{"v":1,"op":"compile","files":{"a.py":"pass"},"command":"python"}',
            b'{"v":1,"op":"test","files":{"a.py":"pass"}}',
            b'{"v":1,"op":"exec","files":{"a.py":"pass"}}',
            b" " * (worker.MAX_INPUT + 1),
            b"[]",
        ):
            with self.assertRaises(ValueError):
                worker.parse(raw)

    def test_bad_paths_and_sensitive_files(self):
        for name in (
            "secrets/settings.py",
            "/absolute.py",
            "../parent.py",
            "lib/../source.py",
            "a//source.py",
            "-flag.py",
            ".git/source.py",
            "a\\source.py",
            "test.py.py",
            "data.json",
            "credentials.py",
            "API_KEY.py",
            "id_ed25519.py",
            "token.py",
            "vendor/lib.py",
            ".hidden.py",
            "node_modules/std.py",
            "foo.py\n",
            "a/" * 12 + "file.py",
            "jarvisinbox/app.py",
            [],
            "x" * 150 + ".py",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                worker.validate_path(name)

    def test_invalid_or_sensitive_contents(self):
        for data in (
            None,
            7,
            "x\x00",
            "x" * (worker.FILE_LIMIT + 1),
            "password='synthetic'",
            "API_KEY: str = 'synthetic'",
            "TEST_TOKEN = 'fixture'",
            "-----BEGIN " + "PRIVATE KEY-----",
            "https://" + "dummy:fixture@example.org/",
            "Bearer artificial_fixture_only",
        ):
            with self.assertRaises(ValueError):
                worker.validate({"v": 1, "op": "compile", "files": {"app.py": data}})

    def test_manifest_bounds(self):
        for count, size in ((65, 0), (9, worker.FILE_LIMIT), (0, 0)):
            with self.assertRaises(ValueError):
                worker.validate(
                    {
                        "v": 1,
                        "op": "compile",
                        "files": {f"a{i}.py": "a" * size for i in range(count)},
                    }
                )

    def test_login_rejects_commands_and_terminals(self):
        for env in ({"SSH_TTY": "abc"}, {"SSH_ORIGINAL_COMMAND": "anything"}):
            result = subprocess.run(["/bin/sh", str(HERE / "login.sh")], env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")

    def test_full_project_limit_round_trips_without_raising_research_budget(self):
        # Use a synthetic stdin peer. No access to the network or a real key.
        data = {
            "v": 1,
            "op": "compile",
            "files": {f"sample{i}.py": "\t" * worker.FILE_LIMIT for i in range(8)},
        }
        worker.validate(data)
        command = [
            "/usr/bin/python3",
            "-ISB",
            "-c",
            "import json,sys; "
            "files=json.load(sys.stdin)['files']; "
            "print(json.dumps({'size':sum(len(v) for v in files.values())}))",
        ]
        with patch.object(client.transport, "_command", return_value=command):
            with self.assertRaises(ValueError):
                client.transport._wire(data, None, 5)
            response = client.transport._wire(data, None, 5, build=True)
        self.assertEqual(response, {"size": worker.TOTAL_LIMIT})

    def test_no_fallback_to_unsandboxed_python(self):
        with patch.object(worker.subprocess, "Popen", side_effect=FileNotFoundError) as launch:
            with self.assertRaises(FileNotFoundError):
                worker.execute(DEMO)
        self.assertEqual(launch.call_count, 1)
        self.assertEqual(launch.call_args.args[0][0], "/usr/bin/bwrap")


class ClientTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = root
        self.enterContext(patch.dict(os.environ, JARVIS_HOME=str(root / "state")))
        self.enterContext(patch.object(Path, "home", return_value=root))
        self.workspace = Workspace(root)
        for name, source in FILES.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(source)
        self.paths = list(FILES)
        self.wire = self.enterContext(patch.object(client.transport, "_wire"))

    def preview(self):
        return client.preview(self.workspace, self.paths, "test")

    def run_project(self, digest, **kwargs):
        return client.run(self.workspace, self.paths, "test", digest, **kwargs)

    def test_preview_local_only_and_stable(self):
        info = self.preview()
        self.paths.reverse()
        self.assertEqual(info, self.preview())
        self.assertEqual(sorted(FILES), [row["path"] for row in info["files"]])
        self.assertEqual(sum(len(text.encode()) for text in FILES.values()), info["bytes"])
        self.assertNotIn("assertEqual", json.dumps(info))
        self.assertNotIn(str(self.root), json.dumps(info))
        self.wire.assert_not_called()

    def test_links_duplicates_and_nonfiles_never_read(self):
        (self.root / "other.py").symlink_to("utils.py")
        (self.root / "through").symlink_to("tests")
        (self.root / "dupe.py").hardlink_to(self.root / "utils.py")
        (self.root / "directory.py").mkdir()
        os.mkfifo(self.root / "pipe.py")
        for paths in (
            ["other.py"],
            ["through/test_small.py"],
            ["dupe.py"],
            ["utils.py"],
            ["directory.py"],
            ["pipe.py"],
            ["tests/test_small.py"] * 2,
        ):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                client.preview(self.workspace, paths)
        self.wire.assert_not_called()

    def test_binding_to_selection_mode_and_content(self):
        digest = self.preview()["digest"]
        with self.assertRaises(ValueError):
            client.run(self.workspace, self.paths, "compile", digest)
        with self.assertRaises(ValueError):
            client.run(self.workspace, ["tests/test_small.py"], "test", digest)
        for invalid in (None, False, "bad", "0" * 64):
            with self.assertRaises(ValueError):
                self.run_project(invalid)
        (self.root / "utils.py").write_text("def twice(x): return 2\n")
        with self.assertRaises(ValueError):
            self.run_project(digest)
        self.wire.assert_not_called()

    def test_approval_transfers_exact_snapshot_only(self):
        result = {"status": "passed", "seconds": 0.1, "output": "4 tests passed"}
        self.wire.return_value = {"v": 1, "ok": True, "result": result}
        self.assertEqual(self.run_project(self.preview()["digest"]), result)
        self.wire.assert_called_once()
        self.assertEqual(self.wire.call_args.args[0], DEMO)
        self.assertEqual(self.wire.call_args.kwargs, {"build": True})

    def test_cancellation_and_compute_stop(self):
        event = threading.Event()
        event.set()
        digest = self.preview()["digest"]
        with self.assertRaisesRegex(ValueError, "stopped"):
            self.run_project(digest, cancel=event)
        marker = self.root / "state/compute-hub/compute-stop"
        marker.parent.mkdir(parents=True)
        marker.touch()
        self.assertFalse(client.health())
        with self.assertRaisesRegex(ValueError, "stopped"):
            self.run_project(digest)
        self.wire.assert_not_called()

    def test_cancel_during_transport_drops_result(self):
        event = threading.Event()

        def respond(*a, **k):
            event.set()
            return {
                "v": 1,
                "ok": True,
                "result": {"status": "passed", "seconds": 1, "output": "ok"},
            }

        self.wire.side_effect = respond
        with self.assertRaisesRegex(ValueError, "stopped"):
            self.run_project(self.preview()["digest"], cancel=event)

    def test_untrusted_build_output_rejected(self):
        result = {"status": "passed", "seconds": 0.1, "output": "done"}
        digest = self.preview()["digest"]
        for update in (
            {"unknown": True},
            {"status": 1},
            {"seconds": float("nan")},
            {"seconds": True},
            {"seconds": -4},
            {"seconds": 100},
            {"output": "\x1b[4m"},
            {"output": "x" * (worker.MAX_OUTPUT + 1)},
            {"output": []},
        ):
            self.wire.return_value = {"v": 1, "ok": True, "result": {**result, **update}}
            with self.assertRaises(ValueError):
                self.run_project(digest)
        self.wire.return_value = {"v": 1, "error": "busy"}
        with self.assertRaisesRegex(ValueError, "Another project"):
            self.run_project(digest)

    def test_build_identity_separate_from_research(self):
        directory = self.root / ".config/jarvis/build-check"
        directory.mkdir(mode=0o700, parents=True)
        pin = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(32)).decode()
        config = {"enabled": True, "user": "jarvis-build", "host": "192.168.20.5"}
        for name, text in (
            ("known_hosts", "jarvis-build ssh-ed25519 " + pin),
            ("node.json", json.dumps(config)),
            ("id_ed25519", "fixture key"),
        ):
            path = directory / name
            path.write_text(text)
            path.chmod(0o600)
        cmd = client.transport._command(build=True)
        self.assertEqual(cmd[-1], "jarvis-build@192.168.20.5")
        self.assertIn("-oHostKeyAlias=jarvis-build", cmd)
        self.assertIn("-oClearAllForwardings=yes", cmd)
        self.assertIn("-oStrictHostKeyChecking=yes", cmd)
        with self.assertRaises((ValueError, OSError)):
            client.transport._command()
        with patch.object(client.transport, "__package__", ""):
            with self.assertRaises(ValueError):
                client.transport._command(build=True)
        (directory / "known_hosts").write_text("jarvis-research ssh-ed25519 " + pin)
        with self.assertRaises(ValueError):
            client.transport._command(build=True)


@unittest.skipUnless(Path("/usr/bin/bwrap").is_file(), "Bubblewrap unavailable")
class SandboxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            worker.execute({"v": 1, "op": "health"})
        except OSError:
            raise unittest.SkipTest(
                "Bubblewrap namespaces unavailable in this environment"
            ) from None

    def check_one(self, source):
        return worker.execute({"v": 1, "op": "test", "files": {"test_small.py": source}})

    def test_compilation_never_runs_project(self):
        result = worker.execute(
            {"v": 1, "op": "compile", "files": {"py_compile.py": "raise Exception('unused')"}}
        )
        self.assertEqual(result["status"], "passed")
        self.assertNotIn("unused", result["output"])
        error = worker.execute({"v": 1, "op": "compile", "files": {"a.py": "def :"}})
        self.assertEqual(error["status"], "failed")
        self.assertIn("a.py", error["output"])

    def test_passing_failing_missing_and_skipped_tests(self):
        self.assertEqual(worker.execute(DEMO)["status"], "passed")
        self.assertEqual(self.check_one("x = 1")["status"], "no_tests")
        skipped = PYTEST.replace("from utils import twice", "@unittest.skip('fixture')")
        self.assertEqual(self.check_one(skipped)["status"], "no_tests")
        self.assertEqual(self.check_one("raise SystemExit(0)")["status"], "failed")
        self.assertEqual(self.check_one("raise AssertionError()")["status"], "failed")

    def test_private_namespace_and_no_residue_between_checks(self):
        source = """import os, unittest, socket
class Checks(unittest.TestCase):
    def test_private(self):
        for name in ('/etc/passwd', '/home', '/opt/jarvis-build', '/proc', '/tmp/earlier'):
            self.assertFalse(os.path.exists(name), name)
        self.assertNotIn("MODEL_PRIVATE_FIXTURE", os.environ)
        self.assertFalse(os.path.exists('/usr/bin/ssh'))
        self.assertEqual([x[1] for x in socket.if_nameindex()], ['lo'])
        with open('/tmp/earlier', 'w') as stream:
            stream.write('temporary')
"""
        with patch.dict(os.environ, MODEL_PRIVATE_FIXTURE="isolate me"):
            for _ in range(2):
                result = self.check_one(source)
                self.assertEqual(result["status"], "passed", result["output"])

    def test_time_and_output_limited(self):
        with patch.object(worker, "SECONDS", 0.45):
            start = time.monotonic()
            self.assertEqual(self.check_one("import time; time.sleep(12)")["status"], "timeout")
            self.assertLess(time.monotonic() - start, 4)
        result = self.check_one("print('x' * 90000)")
        self.assertEqual(result["status"], "output_limit")
        self.assertLessEqual(len(result["output"]), worker.MAX_OUTPUT)

    def test_revoked_reader_stops_the_check(self):
        reader, writer = os.pipe()
        os.close(reader)
        self.addCleanup(os.close, writer)
        start = time.monotonic()
        with self.assertRaises(InterruptedError):
            worker.execute(
                {"v": 1, "op": "test", "files": {"test_small.py": "import time;time.sleep(15)"}},
                disconnect=writer,
            )
        self.assertLess(time.monotonic() - start, 4)
