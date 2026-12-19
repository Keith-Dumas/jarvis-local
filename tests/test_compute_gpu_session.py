"""Fake sockets, sensors, clocks and processes only. No trial, credentials or device access."""

import contextlib
import hashlib
import importlib.util
import io
import json
import ssl
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call, patch

SOURCE = Path(__file__).resolve().parents[1] / "deploy/compute/gpu_session.py"
SPEC = importlib.util.spec_from_file_location("gpu_session", SOURCE)
gpu = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gpu)
ADDRESS = "0x" + "12ab" * 10
ALIAS = "trial" + "ab" * 10
LOGIN = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "login",
    "params": {"agent": "WildRig/1.0.14", "algo": ["quantus"], "login": ALIAS, "pass": "x"},
}
JOB = {"job_id": "abc123", "algo": "quantus"}
AUTH = {"id": 1, "jsonrpc": "2.0", "result": {"status": "OK", "id": "test", "job": JOB}}
SUBMIT = {
    "jsonrpc": "2.0",
    "id": 2,
    "method": "submit",
    "params": {"id": "test", "job_id": "abc123", "nonce": "00" * 8, "result": "01" * 32},
}
OK = {"id": 2, "jsonrpc": "2.0", "result": {"status": "OK"}}
FEE = b"quantus 0.0% fee\n"
RATE = b"10s: 12.34 MH/s\n"


def reading(temp=47, load=19, free=640, total=6144, cap="6.1", card="NVIDIA GeForce GTX 1060"):
    return f"{card}, {cap}, {temp}, {load}, {free}, {total}\n".encode()


class SyntheticSession(unittest.TestCase):
    def setUp(self):
        self.row = gpu.empty()
        self.session = gpu.Session(self.row, ALIAS, ADDRESS)
        self.launch = self.enterContext(patch.object(gpu.subprocess, "Popen"))
        self.sensor = self.enterContext(patch.object(gpu.subprocess, "run"))
        self.socket = self.enterContext(patch.object(gpu.socket, "socket"))
        self.connect = self.enterContext(patch.object(gpu.socket, "create_connection"))
        self.get_cert = self.enterContext(patch.object(gpu.ssl, "get_server_certificate"))
        self.ssl_context = self.enterContext(patch.object(gpu.ssl, "SSLContext"))
        self.enterContext(patch.object(gpu.os, "set_blocking"))
        self.enterContext(patch.object(gpu.os, "getuid", return_value=1000))
        self.enterContext(patch.object(gpu.os, "geteuid", return_value=1000))
        self.enterContext(patch.object(gpu.os, "umask"))
        self.enterContext(patch.object(gpu.signal, "alarm"))
        self.enterContext(patch.object(gpu.sys, "argv", ["gpu_session.py"]))
        self.enterContext(
            patch.object(
                gpu.Path,
                "read_text",
                return_value=("0::/user.slice/jarvis-compute-pool-" + "a" * 32 + ".service\n"),
            )
        )
        self.frames = []

        def capture(fd, data):
            self.assertEqual(fd, 1)
            self.frames.append(json.loads(data))
            return len(data)

        self.write = self.enterContext(patch.object(gpu.os, "write", side_effect=capture))
        self.to_pool = Mock()
        self.to_miner = Mock()

    def stdin(self, raw):
        return patch.object(gpu.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw)))

    def handshake(self):
        self.session.output(FEE, 0)
        self.session.relay(0, gpu.encode(LOGIN), self.to_pool, 1)
        self.session.relay(1, gpu.encode(AUTH), self.to_miner, 2)

    def test_login_replaced_only_upstream_fragmented_frames_and_counts(self):
        self.session.output(b"0.00% f", 0)
        self.assertFalse(self.session.fee_ok)
        self.session.output(b"ee\n", 0)
        login = gpu.encode(LOGIN)
        self.session.relay(0, login[:14], self.to_pool, 1)
        self.to_pool.sendall.assert_not_called()
        self.session.relay(0, login[14:], self.to_pool, 1)
        forwarded = json.loads(self.to_pool.sendall.call_args.args[0])
        self.assertEqual(
            forwarded,
            dict(LOGIN, params={**LOGIN["params"], "login": "POL:" + ADDRESS + ".computeGPU"}),
        )
        self.session.relay(1, gpu.encode(AUTH), self.to_miner, 2)
        self.session.relay(0, gpu.encode(SUBMIT) + gpu.encode(dict(SUBMIT, id=3)), self.to_pool, 3)
        self.assertEqual(self.row["accepted"], 0)
        self.session.relay(
            1, gpu.encode(dict(OK, id=3, result=False)) + gpu.encode(OK), self.to_miner, 4
        )
        self.assertEqual((self.row["accepted"], self.row["rejected"]), (1, 1))
        self.assertFalse(self.session.pending)
        self.assertNotIn(ADDRESS, repr(self.to_miner.sendall.call_args_list))
        self.assertNotIn(ADDRESS, json.dumps(self.row))
        with self.assertRaisesRegex(gpu.Halt, "protocol"):
            self.session.relay(1, gpu.encode(OK), self.to_miner, 5)
        self.assertEqual(self.row["accepted"], 1)

    def test_laptop_shares_are_identifiable_even_with_same_payment_address(self):
        session = gpu.Session(gpu.empty(), ALIAS, ADDRESS, laptop=True)
        session.output(FEE, 1)
        out = session.request(LOGIN, 2)
        self.assertEqual(out["params"]["login"], "POL:" + ADDRESS + ".computeLaptopGPU")
        self.assertEqual(LOGIN["params"]["login"], ALIAS)
        self.assertEqual(
            gpu.argv(12345, ALIAS, "20")[gpu.argv(12345, ALIAS).index("--gpu-limit-compute") + 1],
            "20",
        )
        with self.assertRaises(gpu.Halt):
            gpu.argv(12345, ALIAS, "100")

    def test_login_must_match_one_use_alias_and_release(self):
        with self.assertRaisesRegex(gpu.Halt, "login"):
            self.session.request(LOGIN, 0)
        self.session.output(FEE, 0)
        for params in (
            {"login": "other"},
            {"login": ADDRESS},
            {"pass": "different"},
            {"agent": "WildRig/unknown"},
            {"algo": ["other"]},
            {"extra": "field"},
        ):
            with self.subTest(params=params), self.assertRaisesRegex(gpu.Halt, "login"):
                self.session.request(dict(LOGIN, params={**LOGIN["params"], **params}), 1)
        self.session.request(LOGIN, 1)
        with self.assertRaisesRegex(gpu.Halt, "login"):
            self.session.request(dict(LOGIN, id=2), 2)
        with self.assertRaisesRegex(gpu.Halt, "login"):
            self.session.response(dict(AUTH, result=False), 3)
        self.assertFalse(self.session.authenticated)

    def test_no_delivery_of_reflected_address_or_invalid_job(self):
        for change in (
            {"error": "Problem for " + ADDRESS},
            {"extra": ADDRESS.upper()},
            {"result": {"status": "OK", "job": dict(JOB, algo="other")}},
        ):
            session = gpu.Session(gpu.empty(), ALIAS, ADDRESS)
            session.output(FEE, 0)
            session.request(LOGIN, 1)
            with self.assertRaises(gpu.Halt):
                session.relay(1, gpu.encode({**AUTH, **change}), self.to_miner, 2)
            self.to_miner.sendall.assert_not_called()

    def test_no_unknown_or_duplicate_requests(self):
        self.handshake()
        for change in (
            {"id": True},
            {"id": 1},
            {"id": 2**53},
            {"method": "reconfigure"},
            {"jsonrpc": "1.0"},
            {"extra": True},
            {"params": []},
            {"params": {"job_id": ""}},
            {"params": {"job_id": "test", "algo": "other"}},
            *({"params": {**SUBMIT["params"], k: "override"}} for k in ["login", "wallet", "pass"]),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(gpu.Halt, "protocol"):
                self.session.request({**SUBMIT, **change}, 3)
        self.session.request(SUBMIT, 4)
        with self.assertRaisesRegex(gpu.Halt, "protocol"):
            self.session.request(SUBMIT, 5)
        self.assertEqual(list(self.session.pending), [2])

    def test_malformed_duplicate_and_overlong_frames(self):
        for data in (
            b"[]\n",
            b"{bad}\n",
            b'{"id":1,"id":2}\n',
            b'{"params":{"job_id":1,"job_id":2}}\n',
            b"x" * (gpu.FRAME + 1),
            b"\xff\n",
            b"[" * 1200 + b"]" * 1200 + b"\n",
        ):
            with self.subTest(length=len(data)), self.assertRaisesRegex(gpu.Halt, "protocol"):
                gpu.Session(gpu.empty(), ALIAS, ADDRESS).relay(0, data, self.to_pool, 0)
        self.to_pool.sendall.assert_not_called()
        with self.assertRaisesRegex(gpu.Halt, "connection"):
            self.session.relay(0, b"", self.to_pool, 0)

    def test_shares_require_an_accepted_login_and_a_job(self):
        with self.assertRaisesRegex(gpu.Halt, "protocol"):
            self.session.request(SUBMIT, 1)
        self.session.output(FEE, 1)
        self.session.request(LOGIN, 1)
        self.session.response(dict(AUTH, result={"status": "OK", "id": "test"}), 2)
        with self.assertRaisesRegex(gpu.Halt, "protocol"):
            self.session.request(SUBMIT, 2)
        self.session.response({"jsonrpc": "2.0", "method": "job", "params": JOB}, 3)
        self.assertEqual(self.session.job_at, 3)
        for idx in range(2, 6):
            self.session.request(dict(SUBMIT, id=idx), 4)
            self.session.response(dict(OK, id=idx, result=False), 5)
        self.session.request(dict(SUBMIT, id=6), 6)
        with self.assertRaisesRegex(gpu.Halt, "protocol"):
            self.session.response(dict(OK, id=6, result=False), 7)
        self.assertEqual(self.row["rejected"], 5)

    def test_console_sanitizes_rates_and_never_counts_claimed_shares(self):
        self.session.output(RATE, 0)
        self.assertIsNone(self.row["hashes_per_second"])
        self.handshake()
        self.session.output(b"accepted: 100 rejected: 4 " + ADDRESS.encode() + b"\n", 3)
        self.session.output(b"\x1b[32m10s: 12.", 3)
        self.session.output(b"34 MH/s\x1b[0m\n", 4)
        self.assertEqual(self.row["hashes_per_second"], 12340000)
        self.assertEqual(self.row["state"], "running")
        self.assertEqual(self.row["accepted"] + self.row["rejected"], 0)
        self.assertNotIn(ADDRESS, json.dumps(self.row))
        for text in (b"STUCK", b"HOT", b"ERROR", b"reconnecting", b"10s: 201 MH/s"):
            with self.assertRaisesRegex(gpu.Halt, "runtime"):
                self.session.output(text + b"\n", 5)
        with self.assertRaisesRegex(gpu.Halt, "runtime"):
            self.session.output(b"x" * 65537, 6)

    def test_developer_fee_must_be_known_zero(self):
        for text in (
            b"1% fee",
            b"0.01% Fee",
            b"Can't fetch dev-fee info",
            b"Can't connect to a devfee pool",
        ):
            with self.subTest(text=text), self.assertRaisesRegex(gpu.Halt, "fee"):
                self.session.output(FEE + text + b"\n", 1)

    def test_sensor_limits_and_failure(self):
        self.sensor.return_value.stdout = reading()
        self.assertEqual(gpu.sensor(initial=True), 47)
        self.sensor.return_value.stdout = reading(74, 100, 256)
        self.assertEqual(gpu.sensor(), 74)
        for initial, raw, reason in (
            (True, reading(48), "temperature"),
            (True, reading(load=20), "load"),
            (True, reading(free=639), "load"),
            (False, reading(75), "temperature"),
            (False, reading(free=255), "load"),
            (False, reading(load=101), "sensor"),
            (False, reading(total=8192), "unsupported"),
            (False, reading(cap="8.9"), "unsupported"),
            (False, reading(card="NVIDIA GeForce GTX 1070"), "unsupported"),
            (False, b"N/A", "sensor"),
            (False, reading() * 2, "sensor"),
        ):
            self.sensor.return_value.stdout = raw
            with self.subTest(reason=reason), self.assertRaisesRegex(gpu.Halt, reason):
                gpu.sensor(initial)
        self.sensor.side_effect = subprocess.TimeoutExpired("fake", 1)
        with self.assertRaisesRegex(gpu.Halt, "sensor"):
            gpu.sensor()

    def test_tls_both_leaf_observations_must_match_pin(self):
        leaf = b"fixture, not a certificate"
        pem = ssl.DER_cert_to_PEM_cert(leaf)
        expected = hashlib.sha256(leaf).hexdigest()
        self.get_cert.return_value = pem
        tls = self.ssl_context.return_value.wrap_socket.return_value.__enter__.return_value
        tls.getpeercert.return_value = leaf
        with patch.object(gpu, "PIN", expected):
            with gpu.secure_peer() as peer:
                self.assertIs(peer, tls)
            self.get_cert.assert_called_once_with(("quantus.unmineable.com", 443), timeout=4)
            self.connect.assert_called_once_with(("quantus.unmineable.com", 443), timeout=4)
            self.ssl_context.assert_called_once_with(ssl.PROTOCOL_TLS_CLIENT)
            ctx = self.ssl_context.return_value
            self.assertEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)
            ctx.load_verify_locations.assert_called_once_with(cadata=pem)
            self.assertEqual(ctx.wrap_socket.call_args.kwargs["server_hostname"], gpu.HOST)
            tls.getpeercert.assert_called_once_with(binary_form=True)
            tls.getpeercert.return_value = b"substituted after first observation"
            with self.assertRaisesRegex(gpu.Halt, "tls"), gpu.secure_peer():
                self.fail("Changed peer certificate accepted")
            tls.sendall.assert_not_called()
            self.connect.reset_mock()
            self.get_cert.return_value = ssl.DER_cert_to_PEM_cert(b"different")
            with self.assertRaisesRegex(gpu.Halt, "tls"), gpu.secure_peer():
                self.fail("Incorrect initial certificate accepted")
            self.connect.assert_not_called()
            self.get_cert.side_effect = ssl.SSLError("private")
            with self.assertRaisesRegex(gpu.Halt, "^tls$"), gpu.secure_peer():
                self.fail("TLS failure was ignored")

    def test_reject_foreign_loopback_peer_and_close_listener(self):
        def line(uid, state):
            return f"header\n0: 0100007F:2710 0100007F:4E20 {state} queue timer count {uid} 0"

        for ip, uid, state, child in (
            ("192.168.1.2", 1000, "01", None),
            ("127.0.0.1", 999, "01", None),
            ("127.0.0.1", 1000, "06", None),
            ("127.0.0.1", 1000, "01", 1),
            ("127.0.0.1", 1000, "01", None),
        ):
            server, peer, proc = Mock(), Mock(), Mock()
            server.accept.return_value = peer, (ip, 10000)
            peer.getsockname.return_value = ("127.0.0.1", 20000)
            proc.poll.return_value = child
            with patch.object(gpu.Path, "read_text", return_value=line(uid, state)):
                if ip == "127.0.0.1" and uid == 1000 and state == "01" and child is None:
                    self.assertIs(gpu.local_peer(server, proc), peer)
                    peer.settimeout.assert_called_once_with(1)
                else:
                    with self.assertRaisesRegex(gpu.Halt, "protocol"):
                        gpu.local_peer(server, proc)
                    peer.close.assert_called_once()
                server.close.assert_called_once()

    def test_fixed_loopback_arguments_and_bounded_cleanup(self):
        proc = self.launch.return_value.__enter__.return_value
        proc.poll.return_value = None
        proc.wait.side_effect = [subprocess.TimeoutExpired("fake", 1), 0]
        server = self.socket.return_value.__enter__.return_value
        server.getsockname.return_value = ("127.0.0.1", 24000)
        with (
            patch.object(gpu, "check_binary"),
            patch.object(gpu.runpy, "run_path", return_value={"confine": Mock()}),
            patch.object(gpu.tempfile, "TemporaryDirectory") as directory,
        ):
            directory.return_value.__enter__.return_value = "/tmp/fake"
            with gpu.miner() as (child, _, alias):
                self.assertIs(proc, child)
                self.assertRegex(alias, "^trial[0-9a-f]{20}$")
            server.bind.assert_called_once_with(("127.0.0.1", 0))
            argv = self.launch.call_args.args[0]
            for flag, value in (
                ("--url", "stratum+tcp://127.0.0.1:24000"),
                ("--user", alias),
                ("--algo", "quantus"),
                ("--gpu-list", "0"),
                ("--gpu-temp-limit", "75"),
                ("--gpu-limit-compute", "30"),
            ):
                self.assertEqual(argv.count(flag), 1)
                self.assertEqual(argv[argv.index(flag) + 1], value)
            self.assertIn("--no-watchdog", argv)
            self.assertFalse({"--api-port", "--log-file", "--watchdog"}.intersection(argv))
            self.assertNotIn(ADDRESS, repr(self.launch.call_args))
            self.assertNotIn(gpu.HOST, repr(self.launch.call_args))
            self.assertEqual(self.launch.call_args.kwargs["stdin"], subprocess.DEVNULL)
            self.assertIn("preexec_fn", self.launch.call_args.kwargs)
            proc.terminate.assert_called_once()
            proc.kill.assert_called_once()
            self.assertEqual(proc.wait.call_args_list, [call(1), call(1)])

    def prepare_loop(self, ticks, logs):
        self.sensor.return_value.stdout = reading()
        self.enterContext(patch.object(gpu, "clock", side_effect=ticks))
        self.enterContext(patch.object(gpu.time, "sleep"))
        self.proc = MagicMock()
        self.proc.poll.return_value = None
        self.proc.stdout.read.side_effect = logs
        self.server = Mock()
        self.pool = Mock()
        self.pool.pending.return_value = 0
        self.client = Mock()
        self.enterContext(
            patch.object(gpu, "secure_peer", return_value=contextlib.nullcontext(self.pool))
        )
        self.enterContext(
            patch.object(
                gpu, "miner", return_value=contextlib.nullcontext((self.proc, self.server, ALIAS))
            )
        )
        self.enterContext(
            patch.object(gpu, "local_peer", return_value=contextlib.nullcontext(self.client))
        )
        return self.enterContext(patch.object(gpu.select, "select"))

    def test_in_memory_protocol_loop_stops_and_redacts(self):
        select = self.prepare_loop([0, 0, 1, 2, 3, 4], [FEE, None, RATE, None])
        self.client.recv.side_effect = [gpu.encode(LOGIN), gpu.encode(SUBMIT)]
        self.pool.recv.side_effect = [gpu.encode(AUTH), gpu.encode(OK)]
        select.side_effect = [
            ([], [], []),
            ([self.server], [], []),
            ([], [], []),
            ([self.client, self.pool], [], []),
            ([], [], []),
            ([self.client, self.pool], [], []),
            ([], [], []),
            ([], [], []),
            ([0], [], []),
        ]
        with self.stdin(ADDRESS.encode() + b"\n"):
            gpu.main()
        self.assertEqual(
            self.frames[-1],
            dict(
                gpu.empty(),
                state="stopped",
                reason="stop",
                accepted=1,
                hashes_per_second=12340000,
                temp_c=47,
            ),
        )
        self.assertEqual(self.pool.sendall.call_count, 2)
        self.assertEqual(self.client.sendall.call_count, 2)
        for message in self.frames:
            self.assertEqual(set(message), set(gpu.empty()))
        for secret in (ADDRESS, ALIAS, gpu.HOST, gpu.PIN):
            self.assertNotIn(secret, json.dumps(self.frames))
        self.assertNotIn(ADDRESS, repr(self.client.sendall.call_args_list))

    def test_missing_fee_dead_worker_and_deadline(self):
        select = self.prepare_loop([0, 16], [None])
        select.return_value = ([], [], [])
        with self.assertRaisesRegex(gpu.Halt, "fee"):
            gpu.serve(self.row, ADDRESS)
        self.pool.sendall.assert_not_called()
        with patch.object(gpu, "clock", side_effect=[0, 900]):
            with self.assertRaisesRegex(gpu.Halt, "timeout"):
                gpu.serve(self.row, ADDRESS)
        self.proc.poll.return_value = 1
        self.proc.stdout.read.side_effect = [FEE]
        with patch.object(gpu, "clock", side_effect=[0, 1]):
            with self.assertRaisesRegex(gpu.Halt, "runtime"):
                gpu.serve(self.row, ADDRESS)

    def test_bad_address_cgroup_or_privilege_cannot_start(self):
        with patch.object(gpu, "serve") as serve:
            for raw in (b"\n", b"invalid\n", (ADDRESS + " extra\n").encode(), ADDRESS.encode()):
                with self.stdin(raw):
                    gpu.main()
            with (
                self.stdin(ADDRESS.encode() + b"\n"),
                patch.object(gpu.Path, "read_text", return_value="not-a-unit"),
            ):
                gpu.main()
            with (
                self.stdin(ADDRESS.encode() + b"\n"),
                patch.object(gpu.os, "geteuid", return_value=0),
            ):
                gpu.main()
            serve.assert_not_called()
        self.assertTrue(all(row["reason"] == "permit" for row in self.frames))
        self.assertNotIn(ADDRESS, json.dumps(self.frames))
        self.launch.assert_not_called()
        self.connect.assert_not_called()

    def test_private_exception_and_nonblocking_output_failure(self):
        with (
            self.stdin(ADDRESS.encode() + b"\n"),
            patch.object(gpu, "serve", side_effect=RuntimeError(ADDRESS)),
        ):
            gpu.main()
        self.assertEqual(self.frames, [dict(gpu.empty(), state="failed", reason="runtime")])
        self.write.side_effect = lambda *_: 1
        with self.assertRaisesRegex(gpu.Halt, "stop"):
            gpu.send_status(self.row)

    def test_submit_whitelist_requires_a_known_job_and_bounded_simple_fields(self):
        self.handshake()
        self.to_pool.reset_mock()
        for missing in ("nonce", "id", "job_id"):
            fields = {k: v for k, v in SUBMIT["params"].items() if k != missing}
            with self.assertRaisesRegex(gpu.Halt, "protocol"):
                self.session.request(dict(SUBMIT, params=fields), 3)
        for updates in (
            {"job_id": "not-issued"},
            {"job_id": True},
            {"job_id": 123},
            {"id": ""},
            {"nonce": "a" * 513},
            {"nonce": ""},
            {"nonce": "not hex"},
            {"nonce": 1},
            {"result": {"value": "not flat"}},
            {"redirect": "other host"},
            {"agent": "different"},
            {"wallet": ADDRESS},
        ):
            request = dict(SUBMIT, params={**SUBMIT["params"], **updates})
            with self.subTest(fields=list(updates)), self.assertRaisesRegex(gpu.Halt, "protocol"):
                self.session.relay(0, gpu.encode(request), self.to_pool, 3)
        self.to_pool.sendall.assert_not_called()
        self.assertFalse(self.session.pending)
        self.session.relay(0, gpu.encode(SUBMIT), self.to_pool, 3)
        self.to_pool.sendall.assert_called_once_with(gpu.encode(SUBMIT))

    def test_keepalive_has_no_share_credit(self):
        self.handshake()
        ping = dict(SUBMIT, method="keepalived", params={"id": "test"})
        for fields in (
            {},
            {"id": ""},
            {"id": True},
            {"job_id": "abc123"},
            {"payload": "extra"},
            {"id": {}},
        ):
            with self.assertRaisesRegex(gpu.Halt, "protocol"):
                self.session.request(dict(ping, params=fields), 3)
        self.session.request(ping, 3)
        self.session.response(dict(OK, result={"status": "KEEPALIVED"}), 4)
        self.assertEqual((self.row["accepted"], self.row["rejected"]), (0, 0))
        self.assertFalse(self.session.pending)

    def test_nested_clean_jobs_invalidates_old_ids_and_bounds_history(self):
        self.handshake()
        next_job = {"job_id": "new", "algo": "qpow-poseidon2"}
        update = dict(jsonrpc="2.0", method="job", params=dict(job=next_job, clean_jobs=True))
        self.session.response(update, 3)
        with self.assertRaisesRegex(gpu.Halt, "protocol"):
            self.session.request(SUBMIT, 4)
        self.session.request(dict(SUBMIT, params=dict(SUBMIT["params"], job_id="new")), 4)
        self.session.response(OK, 5)
        for n in range(6):
            self.session.response(dict(update, params=dict(JOB, job_id=f"next-{n}")), n + 6)
        self.assertLessEqual(len(self.session.job_ids), 4)
        with self.assertRaisesRegex(gpu.Halt, "protocol"):
            self.session.request(
                dict(SUBMIT, id=3, params=dict(SUBMIT["params"], job_id="new")), 12
            )
        for job in (
            dict(JOB, job_id=True),
            dict(JOB, job_id="x" * 257),
            dict(JOB, algo="unrelated"),
        ):
            with self.assertRaisesRegex(gpu.Halt, "unsupported"):
                self.session.response(dict(update, params={"job": job}), 13)

    def test_invalid_responses_cannot_authenticate_or_count_shares(self):
        self.session.output(FEE, 0)
        self.session.request(LOGIN, 1)
        for extra in ({"extra": ADDRESS}, {"method": "redirect"}, {"method": "job"}):
            with self.assertRaisesRegex(gpu.Halt, "protocol"):
                self.session.response({**AUTH, **extra}, 2)
            self.assertFalse(self.session.authenticated)
            self.assertIn(1, self.session.pending)
        self.session.response(AUTH, 2)
        self.session.request(SUBMIT, 3)
        for extra in (
            {"result": {"status": "OK", "echo": ADDRESS.upper()}},
            {"method": "job", "params": JOB},
            {"method": "redirect"},
            {"id": True},
        ):
            with self.assertRaisesRegex(gpu.Halt, "protocol"):
                self.session.relay(1, gpu.encode({**OK, **extra}), self.to_miner, 4)
            self.assertIn(2, self.session.pending)
            self.assertEqual(self.row["accepted"] + self.row["rejected"], 0)
        self.to_miner.sendall.assert_not_called()

    def test_fresh_speed_cannot_keep_a_stale_job_alive(self):
        ticks = [0, 0, 1, 31, 61, 91, 121, 151, 181, 182]
        select = self.prepare_loop(ticks, [FEE, None] + [RATE] * 7)
        self.client.recv.return_value = gpu.encode(LOGIN)
        self.pool.recv.return_value = gpu.encode(AUTH)

        def ready(inputs, *_):
            if inputs == [0]:
                return [], [], []
            if inputs == [self.server]:
                return inputs, [], []
            return (inputs if not self.pool.recv.called else []), [], []

        select.side_effect = ready
        with self.assertRaisesRegex(gpu.Halt, "timeout"):
            gpu.serve(self.row, ADDRESS)
        self.pool.recv.assert_called_once()
        self.assertEqual(self.row["hashes_per_second"], 12340000)
        self.assertEqual(self.frames[-1]["state"], "running")
        self.assertEqual(gpu.clock.call_count, len(ticks))
