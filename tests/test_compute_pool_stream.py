"""Drive the pool transport over real anonymous pipes to an isolated Python fixture.

No network, SSH process, enrollment, device key, wallet or workload is involved.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jarvis import compute_pool_stream as transport

ITEM = dict(id="cedar", target="fixture@192.168.255.254")
START = dict(
    action="start", coin="POL", threads=4, minutes=15, address="0x" + "ab" * 20, token="cd" * 32
)
CHECK = dict(START, action="check", address="")
TRIAL = "ef" * 16
FRAME = dict(
    trial=TRIAL, state="running", reason="", accepted=0, rejected=0, hashes_per_second=None
)

# A local child speaks just the wire format. Invalid input to the fixture
# terminates it without an acknowledgment, which must fail the transaction.
CHILD = r"""
import json, os, sys, time
def receive():
    return json.loads(sys.stdin.buffer.readline())
request = receive()
assert request["type"] == "pool_session"
trial = request["trial"]
def frame(state, reason="", **updates):
    row = dict(trial=trial, state=state, reason=reason, accepted=0, rejected=0, hashes_per_second=None)
    row.update(updates)
    return json.dumps(row).encode() + b"\n"
def send(data):
    os.write(1, data)
"""


class PoolTransportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.processes = []
        self.progress = []
        self.offset = 0
        self.permitted = True
        self.code = ""
        fake = SimpleNamespace(
            PIPE=subprocess.PIPE,
            DEVNULL=subprocess.DEVNULL,
            Popen=Mock(side_effect=self.spawn),
        )
        # No real executable appears in the transport's command template.
        self.enterContext(patch.object(transport.nodes, "SSH", ["/not-a-real-transport"]))
        self.enterContext(patch.object(transport, "subprocess", fake))
        self.enterContext(patch.object(transport, "now", lambda: time.monotonic() + self.offset))
        self.send = self.enterContext(patch.object(transport, "_send", wraps=transport._send))
        self.addCleanup(self.check_children)

    def spawn(self, args, **kwargs):
        self.assertEqual(
            args,
            [
                "/not-a-real-transport",
                "-oIdentitiesOnly=yes",
                "-oIdentityAgent=none",
                "-i",
                str(self.root / "devices" / "cedar" / "key"),
                ITEM["target"],
            ],
        )
        self.assertEqual(set(kwargs["env"]), {"HOME", "PATH", "LANG"})
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        for secret in (START["address"], START["token"], "Ai9Y" * 11):
            self.assertNotIn(secret, repr((args, kwargs)))
        kwargs["env"]["HOME"] = str(self.root)
        proc = subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", CHILD + self.code], cwd=self.root, **kwargs
        )
        self.processes.append(proc)
        return proc

    def check_children(self):
        for child in self.processes:
            if child.poll() is None:
                child.kill()
                child.wait()
                self.fail("Transport left an unreaped child")
            self.assertTrue(child.stdin.closed)
            self.assertTrue(child.stdout.closed)

    def exchange(self, code, packet=START, allowed=None, progress=None):
        self.code = code
        before = len(self.processes)
        self.send.reset_mock()
        try:
            return transport.stream(
                self.root,
                ITEM,
                packet,
                allowed or (lambda: self.permitted),
                progress or self.progress.append,
            )
        finally:
            self.assertEqual(len(self.processes) - before, 1, "unexpected reconnect")
            launches = [
                c.args[1]
                for c in self.send.call_args_list
                if c.args[1]["action"] in ("start", "check")
            ]
            self.assertLessEqual(len(launches), 1, "launch replayed on the same pipe")

    def test_check_is_single_request_and_has_no_pulses_or_progress(self):
        code = """
assert request["action"] == "check" and request["address"] == ""
send(frame("checked"))
"""
        before = time.time_ns() // 1_000_000
        first = self.exchange(code, CHECK)
        sent = self.send.call_args.args[1]
        self.assertEqual(
            sent, dict(CHECK, type="pool_session", trial=first["trial"], issued=sent["issued"])
        )
        self.assertRegex(sent["trial"], "^[0-9a-f]{32}$")
        self.assertTrue(before <= sent["issued"] <= time.time_ns() // 1_000_000)
        self.assertEqual(first, dict(FRAME, trial=sent["trial"], state="checked"))
        self.assertEqual(self.send.call_count, 1)
        self.assertNotEqual(first["trial"], self.exchange(code, CHECK)["trial"])
        self.assertFalse(self.progress)

    def test_split_and_coalesced_frames_reach_progress_in_order(self):
        result = self.exchange("""
assert request["action"] == "start"
data = frame("starting")
send(data[:9])
time.sleep(0.02)
send(data[9:] + frame("running",accepted=2,hashes_per_second=2456.5) + frame("completed",accepted=3,rejected=1))
""")
        self.assertEqual([r["state"] for r in self.progress], ["starting", "running"])
        self.assertEqual(self.progress[-1]["hashes_per_second"], 2456.5)
        self.assertEqual(result["state"], "completed")
        self.assertEqual((result["accepted"], result["rejected"]), (3, 1))
        sent = self.send.call_args.args[1]
        self.assertEqual(
            sent, dict(START, type="pool_session", trial=result["trial"], issued=sent["issued"])
        )
        self.assertTrue(all(r["trial"] == result["trial"] for r in self.progress))

    def test_heartbeat_then_stop_only_for_this_trial(self):
        def progress(row):
            self.progress.append(row)
            if row["state"] == "starting":
                self.offset += 4.1
            else:
                self.permitted = False

        result = self.exchange(
            """
send(frame("starting"))
assert receive() == dict(action="pulse", trial=trial)
send(frame("running"))
assert receive() == dict(action="stop", trial=trial)
send(frame("running", accepted=99) + frame("stopped", "stop"))
""",
            progress=progress,
        )
        self.assertEqual(result["state"], "stopped")
        self.assertEqual([r["accepted"] for r in self.progress], [0, 0])
        self.assertEqual(
            [c.args[1]["action"] for c in self.send.call_args_list], ["start", "pulse", "stop"]
        )

    def test_revocation_before_first_write_and_during_check(self):
        with self.assertRaises(ValueError):
            self.exchange("", allowed=lambda: False)
        self.send.assert_not_called()
        with self.assertRaises(ValueError):
            self.exchange('send(frame("checked"))', CHECK, allowed=Mock(side_effect=[True, False]))
        self.assertEqual(self.send.call_count, 1)
        self.assertFalse(self.progress)

    def test_hangup_before_ack_mid_frame_or_after_progress_does_not_relaunch(self):
        for code in ("", 'send(frame("completed")[:-1])', 'send(frame("running"))'):
            with self.subTest(code=code), self.assertRaises(ConnectionError):
                self.exchange(code)
            self.assertEqual(self.send.call_count, 1)
        self.assertEqual(len(self.progress), 1)

    def test_worker_refusal_or_interruption_is_terminal(self):
        for state, reason in (("failed", "permit"), ("interrupted", "temperature")):
            with self.subTest(state=state):
                row = self.exchange(f"send(frame({state!r},{reason!r}))")
                self.assertEqual((row["state"], row["reason"]), (state, reason))
                self.assertFalse(self.progress)
                self.assertEqual(self.send.call_count, 1)

    def test_invalid_frames_never_reach_progress_or_retry(self):
        for code in (
            r'send(b"\n")',
            r'send(b"{oops}\n")',
            r'send(b"\xff\n")',
            r'send(b"null\n")',
            r'send(b"x"*1025)',
            r'send(b" "*1024+frame("running"))',
            'send(frame("running",trial="wrong"))',
            'send(frame("running",unknown="extra"))',
            'send(frame("running",accepted=True))',
            'send(frame("running",hashes_per_second=float("nan")))',
            'send(frame("checked"))',
            'send(frame("failed", "worker-secret"))',
        ):
            with self.subTest(code=code), self.assertRaises(ValueError):
                self.exchange(code)
            self.assertFalse(self.progress)
            self.assertEqual(self.send.call_count, 1)
        with self.assertRaises(ValueError):
            self.exchange('send(frame("running"))', CHECK)

    def test_repeated_json_fields_and_check_statistics_are_rejected(self):
        with self.assertRaises(ValueError):
            self.exchange("""send(b'{"state":"starting",' + frame("completed")[1:])""")
        for field in ("accepted=1", "rejected=2", "hashes_per_second=1.5"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.exchange(f'send(frame("checked",{field}))', CHECK)
        self.assertFalse(self.progress)

    def test_sol_uses_only_the_request_pipe(self):
        sol = dict(START, coin="SOL", address="Ai9Y" * 11)
        result = self.exchange(
            """
assert request["coin"]=="SOL" and request["address"]=="Ai9Y"*11
send(frame("interrupted","stop"))
""",
            sol,
        )
        self.assertEqual(result["state"], "interrupted")
        self.assertEqual(self.send.call_count, 1)

    def test_oversize_and_short_writes_fail_closed(self):
        private_os = SimpleNamespace(
            set_blocking=os.set_blocking, read=os.read, write=Mock(return_value=1)
        )
        with patch.object(transport, "os", private_os):
            with self.assertRaises(ValueError):
                self.exchange("", dict(START, extra="x" * 1024))
            private_os.write.assert_not_called()
            with self.assertRaises(ValueError):
                self.exchange("")
            private_os.write.assert_called_once()

    def test_clock_jump_and_missing_stop_confirmation_time_out(self):
        with (
            patch.object(transport, "now", side_effect=[100, 111]),
            self.assertRaises(TimeoutError),
        ):
            self.exchange("time.sleep(20)")
        self.assertEqual(self.send.call_count, 1)
        with (
            patch.object(transport, "now", side_effect=[100, 100, 107]),
            self.assertRaises(TimeoutError),
        ):
            self.exchange(
                'assert receive() == dict(action="stop",trial=trial)\ntime.sleep(20)',
                allowed=Mock(side_effect=[True, False]),
            )
        self.assertEqual([c.args[1]["action"] for c in self.send.call_args_list], ["start", "stop"])
        self.assertFalse(self.progress)

    def test_frame_boundaries_and_strict_value_types(self):
        encoded = json.dumps(FRAME).encode()
        self.assertEqual(transport.decode(encoded.ljust(1024), TRIAL, False), FRAME)
        with self.assertRaises(ValueError):
            transport.decode(encoded.ljust(1025), TRIAL, False)
        for bad in (
            dict(state="invalid"),
            dict(state=[]),
            dict(state="stopped"),
            dict(state="interrupted"),
            dict(state="checked"),
            dict(reason="busy"),
            dict(reason=None),
            dict(rejected=1.0),
            dict(accepted=-1),
            dict(rejected=10**9 + 1),
            dict(hashes_per_second=0),
            dict(hashes_per_second=10**8),
            dict(hashes_per_second=True),
            dict(hashes_per_second=float("inf")),
            dict(hashes_per_second="123"),
        ):
            with self.subTest(fields=bad), self.assertRaises(ValueError):
                transport.decode(json.dumps({**FRAME, **bad}).encode(), TRIAL, False)
