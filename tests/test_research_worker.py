"""Offline tests for the disposable SSH research command. No account or networking."""

import fcntl
import importlib.util
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis import research_node, web_search

PROJECT = Path(__file__).resolve().parents[1]
DEPLOY = PROJECT / "deploy" / "research"
SPEC = importlib.util.spec_from_file_location("research_worker", DEPLOY / "worker.py")
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)
DOC = "https://docs.python.org/3/library/pathlib.html"
CONTRACT = {"v": 2, "provider": "duckduckgo"}
READY = b'{"v":2,"provider":"duckduckgo","ready":true}\n'
HEALTH = {**CONTRACT, "op": "health"}
QUICK = {**CONTRACT, "op": "search", "query": "Python pathlib"}
DEEP = {**CONTRACT, "op": "research", "query": DOC, "budget": 4096, "seconds": 5}

# Emulate a system-owned installation as the unprivileged test user. Only
# the test harness can change the trust root or replace the network methods.
STAGE = """
import importlib.util, os, resource, sys
from pathlib import Path

def deny(event,args):
    if event.startswith("socket.") or event=="subprocess.Popen":
        raise AssertionError("No live network or subprocesses")
sys.addaudithook(deny)
path = Path(sys.argv[1])
fixture = sys.argv[2]
spec = importlib.util.spec_from_file_location("tested",path)
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)
w.ROOT = path.parent
w.OWNER = os.getuid()
installed = w.provider
sys.argv = [str(path)] + sys.argv[3:]
def provider():
    assert "JARVIS_RESEARCH_NODE" not in os.environ
    assert sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
    assert resource.getrlimit(resource.RLIMIT_FSIZE)[1] == 0
    assert 0 < resource.getrlimit(resource.RLIMIT_AS)[1] <= 384 * 1024**2
    web = installed()
    def search(name, query, cancel, deadline):
        assert name == "duckduckgo"
        if fixture == "failure":
            raise RuntimeError("PRIVATE-DIAGNOSTIC")
        return [{"title":"Python reference", "url":"https://docs.python.org/3/library/pathlib.html",
                 "snippet":"An example with pathlib."}]
    def read(url, *, cancel, deadline):
        if fixture == "hold":
            cancel.wait(5)
            return ""
        return "Pathlib handles paths. More about directories and files."
    web._isolated = search
    web._module("page_read").read_research_page = read
    return web
w.provider = provider
raise SystemExit(w.main())
"""


class ResearchInputTests(unittest.TestCase):
    def test_only_the_one_requested_operation_is_accepted(self):
        for body in (QUICK, DEEP, HEALTH):
            self.assertEqual(worker.parse(json.dumps(body).encode(), web_search), body)
        bad = [
            {},
            None,
            [],
            3,
            [*QUICK.items()],
            {"v": 1, "op": "health"},
            {"v": 1, "op": "search", "query": "Python pathlib"},
            {"v": 2, "op": "search", "query": "Python pathlib"},
            dict(HEALTH, messages=[]),
            dict(HEALTH, provider="DuckDuckGo"),
            dict(QUICK, v=1),
            dict(QUICK, provider="other"),
            dict(QUICK, v=True),
            dict(QUICK, v=2.0),
            dict(QUICK, op="execute"),
            dict(QUICK, url=DOC),
            dict(QUICK, seconds=1),
            dict(DEEP, history=[]),
            dict(DEEP, provider="public"),
            dict(DEEP, messages=[{"role": "user", "content": "private"}]),
            dict(DEEP, tool_calls=[]),
            dict(DEEP, budget=511),
            dict(DEEP, budget=36001),
            dict(DEEP, seconds=False),
            dict(DEEP, seconds=0),
            dict(DEEP, seconds=61),
        ]
        for query in (
            "",
            "  ",
            "hi\nthere",
            "password: hidden",
            "token=hidden",
            "~/private.txt",
            "abcdef@example.invalid",
            "http://docs.python.org/",
            "https://127.0.0.1/",
            "https://printer.lan/",
            "https://public.org/v.zip",
            "https://public.org/?token=secret",
            "a " * 6001,
            4,
            None,
        ):
            bad.append(dict(DEEP, query=query))
        for index, body in enumerate(bad):
            with self.subTest(index=index), self.assertRaises(ValueError):
                worker.parse(json.dumps(body).encode(), web_search)

    def test_framing_duplicate_keys_and_payload_limits(self):
        valid = b'{"v":2,"provider":"duckduckgo","op":"health"}'
        self.assertEqual(worker.parse(valid.ljust(65536), web_search)["op"], "health")
        for raw in (
            valid + valid,
            valid + b"\n{}",
            b"\xff",
            valid.ljust(65537),
            b'{"v":1,"op":"health","v":2,"provider":"duckduckgo"}',
            b'{"op":"search","op":"health","v":2,"provider":"duckduckgo"}',
        ):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                worker.parse(raw, web_search)
        with self.assertRaises(ValueError):
            worker.encode({"data": "😃" * 65536})


class ResearchProcessTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("login.sh", "worker.py"):
            shutil.copyfile(DEPLOY / name, self.root / ("login" if name == "login.sh" else name))
        for name in ("page_read.py", "web_search.py", "web_research.py"):
            shutil.copyfile(PROJECT / "src" / "jarvis" / name, self.root / name)
        for name in worker.SLOTS:
            (self.root / name).touch()
        for f in self.root.iterdir():
            f.chmod(0o644)

    def command(self, fixture, *args):
        return [sys.executable, "-ISB", "-c", STAGE, str(self.root / "worker.py"), fixture, *args]

    def run_one(self, payload, fixture="normal", *, env=None, args=(), status=0, ready=True):
        if type(payload) is not bytes:
            payload = json.dumps(payload).encode()
        proc = subprocess.run(
            self.command(fixture, *args),
            input=payload,
            capture_output=True,
            env={"JARVIS_RESEARCH_NODE": "must-be-removed", **(env or {})},
            timeout=4,
        )
        self.assertEqual(proc.stderr, b"")
        self.assertEqual(proc.returncode, status)
        if status:
            self.assertEqual(proc.stdout, b"")
            return None
        self.assertEqual(proc.stdout.startswith(READY), ready)
        response = proc.stdout.removeprefix(READY)
        self.assertEqual(response.count(b"\n"), 1)
        self.assertTrue(proc.stdout.endswith(b"\n"))
        self.assertLessEqual(len(response), 262144)
        return json.loads(response)

    def test_readonly_health_and_search(self):
        before = {p: p.stat().st_mtime_ns for p in self.root.iterdir()}
        self.assertEqual(self.run_one(HEALTH), {**CONTRACT, "ok": True})
        packet = self.run_one(QUICK)
        self.assertEqual(set(packet), {"v", "provider", "ok", "result"})
        self.assertEqual(packet["provider"], "duckduckgo")
        self.assertEqual(
            packet["result"],
            [{"title": "Python reference", "url": DOC, "snippet": "An example with pathlib."}],
        )
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.root.iterdir()}, before)

    def test_client_uses_same_verified_channel_for_health_and_query(self):
        with patch.object(research_node, "_command", return_value=self.command("normal")):
            self.assertTrue(research_node.health())
            result = research_node.search(
                QUICK["query"],
                validate_query=web_search.validate_query,
                safe_url=web_search.safe_url,
                context=web_search.context,
                cancel=None,
            )
            self.assertEqual(result[0]["url"], DOC)

    def test_unmatched_installed_provider_never_requests_input(self):
        helper = self.root / "web_search.py"
        original = helper.read_text()
        for declaration in ("del SEARCH_PROVIDER", "SEARCH_PROVIDER = 'legacy'"):
            helper.write_text(original + "\n" + declaration + "\n")
            with (
                self.subTest(declaration=declaration),
                patch.object(research_node, "_command", return_value=self.command("normal")),
                patch.object(research_node.os, "write") as sent,
            ):
                self.assertFalse(research_node.health())
                self.assertIsNone(research_node._request(QUICK, None, 3))
                sent.assert_not_called()

    def test_page_ranking_returns_rows_without_control_fields(self):
        data = self.run_one(DEEP)
        self.assertTrue(data["ok"])
        result = data["result"]
        self.assertEqual(set(result), {"queries", "rows"})
        self.assertEqual(result["queries"], 0)
        (row,) = result["rows"]
        self.assertEqual(set(row), {"title", "url", "excerpt", "read"})
        self.assertTrue(row["read"])
        self.assertEqual(row["url"], DOC)
        self.assertIn("directories", row["excerpt"])

    def test_opaque_errors_and_forced_command(self):
        self.assertEqual(self.run_one(b"{}\n{}"), {"v": 2, "ok": False, "error": "invalid"})
        self.assertEqual(
            self.run_one(QUICK, "failure"), {"v": 2, "ok": False, "error": "unavailable"}
        )
        self.run_one(QUICK, env={"SSH_ORIGINAL_COMMAND": "cat"}, status=1)
        self.run_one(QUICK, env={"SSH_TTY": "/dev/pts/7"}, status=1)
        self.run_one(QUICK, args=["extra"], status=1)

    def test_writable_or_replaced_sources_do_not_load(self):
        file = self.root / "web_research.py"
        file.chmod(0o666)
        unavailable = {"v": 2, "ok": False, "error": "unavailable"}
        self.assertEqual(self.run_one(DEEP, ready=False), unavailable)
        file.chmod(0o644)
        other = self.root / "renamed.py"
        file.rename(other)
        file.symlink_to(other)
        self.assertEqual(self.run_one(DEEP, ready=False), unavailable)

    def test_two_read_only_slots_and_no_background_queue(self):
        first, second = [self.enterContext((self.root / name).open("rb")) for name in worker.SLOTS]
        fcntl.flock(first, fcntl.LOCK_EX)
        self.assertTrue(self.run_one(QUICK)["ok"])
        fcntl.flock(second, fcntl.LOCK_EX)
        self.assertEqual(self.run_one(QUICK), {"v": 2, "ok": False, "error": "busy"})
        fcntl.flock(first, fcntl.LOCK_UN)
        self.assertTrue(self.run_one(QUICK)["ok"])

    def test_request_half_close_is_normal_but_disconnect_cancels(self):
        # SSH can use one socket for both directions. A request ending in EOF
        # must not kill the long-running lookup while the reader remains open.
        client, server = socket.socketpair()
        with (
            client,
            server,
            subprocess.Popen(
                self.command("hold"), stdin=server, stdout=server, stderr=subprocess.PIPE
            ) as proc,
        ):
            try:
                client.settimeout(2)
                self.assertEqual(client.recv(len(READY), socket.MSG_WAITALL), READY)
                client.sendall(json.dumps(DEEP).encode())
                client.shutdown(socket.SHUT_WR)
                deadline = time.monotonic() + 2
                with (self.root / worker.SLOTS[0]).open("rb") as lock:
                    while time.monotonic() < deadline:
                        try:
                            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            break
                        fcntl.flock(lock, fcntl.LOCK_UN)
                        time.sleep(0.02)
                    else:
                        self.fail("Request did not acquire its slot")
                    self.assertIsNone(proc.poll())
                    client.close()
                    self.assertEqual(proc.wait(timeout=2), 1)
                    self.assertEqual(proc.stderr.read(), b"")
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                if proc.poll() is None:
                    proc.kill()
