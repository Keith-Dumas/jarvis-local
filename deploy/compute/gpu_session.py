"""One restricted Quantus sidecar within a reviewed CPU session. No standalone mining."""

import contextlib
import ctypes
import errno
import hashlib
import json
import os
import re
import runpy
import secrets
import select
import signal
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BINARY = ROOT / "dual" / "wildrig-ng"
HOST = "quantus.unmineable.com"
# First-use observation on two machines and both documented TLS ports. No CA attestation.
PIN = "37f3bc334d930c8766cefbc4b79e5788b82d2d37fba89ee33123db7cb38acdbd"
DIGEST = "c5028b7fb1159c06d8e795c87d0b0cfe56f3f5cac9d031473627668f192ae104"
FRAME = 65536
REASONS = {
    "tls",
    "temperature",
    "permit",
    "sensor",
    "connection",
    "protocol",
    "login",
    "runtime",
    "load",
    "binary",
    "timeout",
    "stop",
    "fee",
    "unsupported",
}


class Halt(Exception):
    pass


def clock():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def check_binary():
    folder = BINARY.parent
    s = folder.lstat()
    if not stat.S_ISDIR(s.st_mode) or stat.S_IMODE(s.st_mode) != 0o700 or s.st_uid != os.getuid():
        raise Halt("binary")
    with os.fdopen(os.open(BINARY, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o500
            or info.st_size != 46896328
            or hashlib.file_digest(stream, "sha256").hexdigest() != DIGEST
        ):
            raise Halt("binary")


def sensor(initial=False):
    try:
        raw = subprocess.run(
            [
                "/usr/bin/nvidia-smi",
                "--query-gpu=name,compute_cap,temperature.gpu,utilization.gpu,memory.free,memory.total",
                "--format=csv,noheader,nounits",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=1,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        ).stdout
        card, cap, temp, load, free, total = (s.strip() for s in raw.decode("ascii").split(","))
        temp, load, free, total = map(int, (temp, load, free, total))
    except (OSError, ValueError, subprocess.SubprocessError):
        raise Halt("sensor") from None
    if "GTX 1060" not in card or "NVIDIA" not in card or cap != "6.1" or total != 6144:
        raise Halt("unsupported")
    if not 0 < temp < 120 or not 0 <= load <= 100 or not 0 <= free <= total:
        raise Halt("sensor")
    if temp >= (48 if initial else 75):
        raise Halt("temperature")
    if (initial and load >= 20) or free < (640 if initial else 256):
        raise Halt("load")
    return temp


def sandbox(home, port, confine):
    # Landlock restricts TCP by destination port, not IP. The fixed argv specifies
    # only loopback. Deny other Internet socket types and extra address families.
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ctypes.c_void_p
    ctx = ctypes.c_void_p(lib.seccomp_init(0x7FFF0000))
    if not ctx.value:
        raise Halt("unsupported")

    class Cmp(ctypes.Structure):
        _fields_ = [
            ("index", ctypes.c_uint),
            ("op", ctypes.c_uint),
            ("a", ctypes.c_uint64),
            ("b", ctypes.c_uint64),
        ]

    def deny(name, *criteria):
        nr = lib.seccomp_syscall_resolve_name(name.encode())
        args = (Cmp * len(criteria))(*criteria)
        if nr < 0 or lib.seccomp_rule_add_array(
            ctx, 0x50000 | errno.EPERM, nr, len(criteria), args
        ):
            raise Halt("unsupported")

    try:
        for name in ("io_uring_setup", "io_uring_enter", "io_uring_register", "accept", "accept4"):
            deny(name)
        # Only AF_INET TCP streams and AF_UNIX driver sockets are needed.
        deny("socket", Cmp(0, 6, 2, 0))
        deny("socket", Cmp(0, 4, socket.AF_INET, 0), Cmp(1, 7, 15, socket.SOCK_DGRAM))
        deny("socket", Cmp(0, 4, socket.AF_INET, 0), Cmp(1, 7, 15, socket.SOCK_RAW))
        if lib.seccomp_load(ctx):
            raise Halt("unsupported")
    finally:
        lib.seccomp_release(ctx)
    confine(home, relay_port=port)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM):
            raise Halt("unsupported")
    except PermissionError:
        pass


def argv(port, alias, compute="30"):
    if compute not in ("20", "30"):
        raise Halt("unsupported")
    return [
        str(BINARY),
        "--algo",
        "quantus",
        "--gpu-list",
        "0",
        "--gpu-no-opencl",
        "--gpu-temp-limit",
        "75",
        "--gpu-temp-resume",
        "47",
        "--gpu-limit-compute",
        compute,
        "--quantus-kernel",
        "1",
        "--ui-plain",
        "--ui-no-color",
        "--ui-print-time",
        "3",
        "--ui-no-pool-list",
        "--no-watchdog",
        "--pool-retries",
        "1",
        "--pool-retry-pause",
        "3600",
        "--url",
        f"stratum+tcp://127.0.0.1:{port}",
        "--user",
        alias,
        "--pass",
        "x",
    ]


@contextlib.contextmanager
def miner(compute="30"):
    check_binary()
    base = runpy.run_path(str(ROOT / "gpu_benchmark.py"))
    with tempfile.TemporaryDirectory(dir="/tmp") as home, socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        alias = "trial" + secrets.token_hex(10)
        env = dict(
            RES_OPTIONS="use-vc attempts:1 timeout:2",
            HOME=home,
            TMPDIR=home,
            PATH="/usr/bin:/bin",
            LANG="C",
            CUDA_VISIBLE_DEVICES="0",
            CUDA_CACHE_DISABLE="1",
        )
        with subprocess.Popen(
            argv(port, alias, compute),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=home,
            env=env,
            bufsize=0,
            preexec_fn=lambda: sandbox(home, port, base["confine"]),
        ) as proc:
            try:
                os.set_blocking(proc.stdout.fileno(), False)
                yield proc, server, alias
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(1)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(1)


def local_peer(server, proc):
    # Limit this one-shot relay to the worker account. It is closed immediately
    # after accepting, before any pool authentication.
    conn, (ip, port) = server.accept()
    server.close()
    try:
        local = conn.getsockname()[1]
        if ip != "127.0.0.1" or proc.poll() is not None:
            raise Halt("protocol")
        for line in Path("/proc/self/net/tcp").read_text().splitlines()[1:]:
            fields = line.split()
            if fields[1:4] == [f"0100007F:{port:04X}", f"0100007F:{local:04X}", "01"] and fields[
                7
            ] == str(os.getuid()):
                # The worker is a single-user boundary. Landlock can make
                # child fd links unreadable even by its own parent. Check
                # the kernel's originating uid AND the one-use login alias.
                conn.settimeout(1)
                return conn
        raise Halt("protocol")
    except BaseException:
        conn.close()
        raise


@contextlib.contextmanager
def secure_peer():
    """Retrieve public cert material only. Trust the exact reviewed leaf for this host only."""
    try:
        pem = ssl.get_server_certificate((HOST, 443), timeout=4)
        if hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest() != PIN:
            raise Halt("tls")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_verify_locations(cadata=pem)
        with (
            socket.create_connection((HOST, 443), timeout=4) as sock,
            ctx.wrap_socket(sock, server_hostname=HOST) as tls,
        ):
            if hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest() != PIN:
                raise Halt("tls")
            tls.settimeout(1)
            yield tls
    except (ssl.SSLError, ValueError):
        raise Halt("tls") from None


def empty():
    return dict(
        state="checking", reason="", accepted=0, rejected=0, hashes_per_second=None, temp_c=None
    )


def unique(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise Halt("protocol")
    return d


def encode(row):
    raw = json.dumps(row, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    if len(raw) > FRAME:
        raise Halt("protocol")
    return raw


class Session:
    """One login, one job stream. Only acknowledged submit ids count as shares."""

    def __init__(self, row, alias, address, *, laptop=False):
        self.worker = ".computeLaptopGPU" if laptop else ".computeGPU"
        self.row = row
        self.alias = alias
        self.address = address
        self.pending = {}
        self.login = None
        self.last_id = -1
        self.job_ids = []
        self.authenticated = False
        self.fee_ok = False
        self.speed_at = self.job_at = None
        self.console = b""
        self.buffers = [b"", b""]

    def output(self, data, now):
        self.console += data
        if len(self.console) > 65536:
            raise Halt("runtime")
        lines = self.console.split(b"\n")
        self.console = lines.pop()
        for line in lines:
            text = re.sub(rb"\x1b\[[0-9;]*m", b"", line.lower())
            if (
                b"can't fetch dev-fee" in text
                or b"dev-fee pool" in text
                or b"can't connect to a devfee" in text
            ):
                raise Halt("fee")
            for rate in re.findall(rb"(\d+(?:\.\d+)?)\s*%\s*fee\b", text):
                if float(rate) != 0:
                    raise Halt("fee")
                self.fee_ok = True
            if re.search(
                rb"\b(?:hot|stuck|paused|failed|error|reconnecting|not supported|overheat)\b", text
            ):
                raise Halt("runtime")
            match = re.search(rb"\b10s:\s*(\d{1,4}(?:\.\d{1,6})?)\s*mh/s\b", text)
            if match and self.job_at is not None:
                value = float(match[1]) * 1e6
                if not 0 < value < 2e8:
                    raise Halt("runtime")
                self.speed_at = now
                self.row.update(state="running", hashes_per_second=value)

    def request(self, msg, now):
        method = msg.get("method")
        idx = msg.get("id")
        arg = msg.get("params")
        if (
            type(idx) is not int
            or not self.last_id < idx < 2**53
            or len(self.pending) >= 64
            or type(arg) is not dict
            or msg.get("jsonrpc") != "2.0"
            or set(msg) != {"id", "jsonrpc", "method", "params"}
        ):
            raise Halt("protocol")
        if method == "login":
            if (
                self.login is not None
                or not self.fee_ok
                or arg
                != dict(agent="WildRig/1.0.14", algo=["quantus"], login=self.alias, **{"pass": "x"})
            ):
                raise Halt("login")
            self.login = idx
            msg = dict(msg, params=dict(arg, login="POL:" + self.address + self.worker))
        elif not self.authenticated or method not in ("submit", "keepalived"):
            raise Halt("protocol")
        elif type(arg.get("id")) is not str or not 0 < len(arg["id"]) <= 512:
            raise Halt("protocol")
        elif method == "keepalived":
            if set(arg) != {"id"}:
                raise Halt("protocol")
        elif (
            set(arg) - {"id", "job_id", "nonce", "result", "algo"}
            or arg.get("job_id") not in self.job_ids
            or type(arg.get("nonce")) is not str
            or not re.fullmatch("[a-fA-F0-9]{2,256}", arg["nonce"])
            or any(type(v) not in (str, int) or len(str(v)) > 512 for v in arg.values())
            or str(arg.get("algo", "quantus")).lower() not in ("quantus", "qpow-poseidon2")
        ):
            raise Halt("protocol")
        self.last_id = idx
        self.pending[idx] = (method, now)
        return msg

    def job(self, job, now):
        if type(job) is dict and "job" in job:
            if job.get("clean_jobs") is True:
                self.job_ids.clear()
            job = job["job"]
        if (
            type(job) is not dict
            or type(job.get("job_id")) is not str
            or not 0 < len(job["job_id"]) <= 256
            or str(job.get("algo", "quantus")).lower() not in ("quantus", "qpow-poseidon2")
        ):
            raise Halt("unsupported")
        self.job_ids = [*self.job_ids[-3:], job["job_id"]]
        self.job_at = now

    def response(self, msg, now):
        raw = encode(msg)
        if (
            self.login is None
            or self.address.lower().encode() in raw.lower()
            or (
                "method" in msg
                and (
                    msg.get("method") != "job"
                    or not self.authenticated
                    or "error" in msg
                    or "result" in msg
                )
            )
        ):
            raise Halt("protocol")
        if msg.get("method") == "job" and self.authenticated:
            self.job(msg.get("params"), now)
        else:
            idx = msg.get("id")
            if type(idx) is not int or idx not in self.pending:
                raise Halt("protocol")
            method, _ = self.pending.pop(idx)
            result = msg.get("result")
            ok = not msg.get("error") and (
                result is True or type(result) is dict and result.get("status") == "OK"
            )
            if method == "login":
                if not ok or type(result) is not dict:
                    raise Halt("login")
                self.authenticated = True
                if result.get("job") is not None:
                    self.job(result["job"], now)
            elif method == "submit":
                if ok:
                    self.row["accepted"] += 1
                elif msg.get("error") or result is False:
                    self.row["rejected"] += 1
                    if self.row["rejected"] >= 5 and not self.row["accepted"]:
                        raise Halt("protocol")
                else:
                    raise Halt("protocol")
            elif not ok and not (type(result) is dict and result.get("status") == "KEEPALIVED"):
                raise Halt("protocol")
        return msg

    def relay(self, side, data, to, now):
        if not data:
            raise Halt("connection")
        self.buffers[side] += data
        if len(self.buffers[side]) > FRAME:
            raise Halt("protocol")
        while b"\n" in self.buffers[side]:
            line, self.buffers[side] = self.buffers[side].split(b"\n", 1)
            try:
                msg = json.loads(line, object_pairs_hook=unique)
                if type(msg) is not dict:
                    raise Halt("protocol")
                out = self.response(msg, now) if side else self.request(msg, now)
                to.sendall(encode(out))
            except (RecursionError, TypeError, ValueError, OverflowError):
                raise Halt("protocol") from None


def send_status(row):
    data = encode(row)
    if os.write(1, data) != len(data):
        raise Halt("stop")


def serve(row, address, *, profile=None):
    # Only the separate laptop controller supplies an in-process hardware
    # profile. The remote worker accepts no profile input or extra commands.
    reading = sensor if profile is None else profile.sensor
    end = clock() + 894 if profile is not None else None
    row.update(state="starting", temp_c=reading(initial=True))
    launch = miner() if profile is None else miner(profile.compute)
    send_status(row)
    # Establish and validate upstream before exposing a loopback listener.
    with secure_peer() as pool, launch as (proc, server, alias), contextlib.ExitStack() as stack:
        client = None
        session = Session(row, alias, address, laptop=profile is not None)
        started = clock()
        next_sensor = next_send = started
        while True:
            now = clock()
            if not 0 <= now - started < 900:
                raise Halt("timeout")
            if select.select([0], [], [], 0)[0]:
                raise Halt("stop")
            if end is not None and now >= end:
                if row["state"] != "running":
                    raise Halt("timeout")
                return
            if now >= next_sensor:
                row["temp_c"] = reading()
                next_sensor = now + 0.7
            chunk = proc.stdout.read(16384)
            if chunk:
                session.output(chunk, now)
            if proc.poll() is not None:
                raise Halt("runtime")
            if now >= next_send:
                send_status(row)
                next_send = now + 1
            if not session.fee_ok and now - started > 15:
                raise Halt("fee")
            if (
                not session.authenticated
                and now - started > 24
                or session.job_at is None
                and now - started > 40
                or now - (session.speed_at or started) > 50
                or (session.job_at is not None and now - session.job_at > 180)
                or any(now - t > 25 for _, t in session.pending.values())
            ):
                raise Halt("timeout")
            if client is None:
                if select.select([server], [], [], 0.1)[0]:
                    client = stack.enter_context(local_peer(server, proc))
                continue
            if not session.fee_ok:
                time.sleep(0.05)
                continue
            read = select.select([client, pool], [], [], 0.10)[0]
            if client in read:
                session.relay(0, client.recv(8192), pool, now)
            if pool in read or pool.pending():
                session.relay(1, pool.recv(16384), client, now)


def main():
    os.umask(0o077)
    row = empty()
    try:
        if (
            len(sys.argv) != 1
            or os.geteuid() == 0
            or not re.search(
                r"/jarvis-compute-pool-[0-9a-f]{32}\.service$",
                Path("/proc/self/cgroup").read_text().strip(),
            )
        ):
            raise Halt("permit")
        signal.alarm(6)
        public = sys.stdin.buffer.readline(45)
        signal.alarm(0)
        if not re.fullmatch(rb"0x[a-fA-F0-9]{40}\n", public):
            raise Halt("permit")
        os.set_blocking(1, False)
        serve(row, public.decode().strip())
    except Halt as err:
        reason = str(err) if str(err) in REASONS else "runtime"
    except (OSError, TimeoutError):
        reason = "connection"
    except Exception:
        reason = "runtime"
    row.update(state="stopped" if reason == "stop" else "failed", reason=reason)
    with contextlib.suppress(OSError, Halt):
        send_status(row)


if __name__ == "__main__":
    main()
