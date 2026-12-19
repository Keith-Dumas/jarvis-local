"""One reviewed CPU session, optionally paired with a limited GPU trial. No wallet keys, job queue, background restarts or log files."""

import contextlib
import ctypes
import fcntl
import hashlib
import hmac
import json
import os
import re
import runpy
import secrets
import select
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path.home() / ".local/share/jarvis-compute"
HOST = "rx.unmineable.com:443"
PIN = "79b155b671cff2f827d5a9a8e4d608e0194b64799d82679876758fdb59e88997"
FIELDS = {"type", "token", "trial", "issued", "threads", "minutes", "address", "action", "coin"}
LEASE = 15
FRAME = 1024


class End(Exception):
    """Only fixed codes cross the trust boundary."""

    def __init__(self, reason, state="failed"):
        self.reason, self.state = reason, state


def worker():
    return SimpleNamespace(**runpy.run_path(str(ROOT / "worker.py")))


GPU_REASONS = {
    "",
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


def gpu_status():
    return dict(
        state="checking", reason="", accepted=0, rejected=0, hashes_per_second=None, temp_c=None
    )


def dual_grant(w, base, extra, body):
    if (
        "gpu-copy" not in base["profiles"]
        or body["coin"] != "POL"
        or body["minutes"] != 15
        or body["action"] != "start"
        or type(body["gpu_token"]) is not str
        or not re.fullmatch("[a-f0-9]{64}", body["gpu_token"])
        or body["gpu_token"] in (base["token"], extra["token"])
    ):
        raise ValueError
    for name in ("dedicated.json", "dual-permit.json"):
        w.private(ROOT / name)
    path = ROOT / "dual-permit.json"
    record = json.loads(path.read_bytes(), object_pairs_hook=w.unique)
    if (
        type(record) is not dict
        or type(record.get("expires")) is not int
        or set(record) != {"identity", "expires", "pool", "token"}
        or record["identity"] != w.identity(base)
        or record["expires"] != extra["expires"]
        or record["pool"] != hashlib.sha256(extra["token"].encode()).hexdigest()
        or not hmac.compare_digest(record["token"], body["gpu_token"])
    ):
        raise ValueError
    return tuple(
        (ROOT / n).stat().st_ctime_ns
        for n in (
            "dedicated.json",
            "dual-permit.json",
            "gpu_benchmark.py",
            "gpu_session.py",
            "dual/wildrig-ng",
        )
    )


def verify_gpu(w):
    try:
        for name in ("gpu_benchmark.py", "gpu_session.py"):
            w.private(ROOT / name, limit=65536)
        helper = SimpleNamespace(**runpy.run_path(str(ROOT / "gpu_session.py")))
        helper.check_binary()
        helper.sensor(initial=True)
    except (OSError, ValueError, KeyError):
        raise End("binary") from None
    except Exception as exc:
        raise End(str(exc) if str(exc) in ("temperature", "load") else "unit") from None


def sanitize_report(line, old):
    row = json.loads(line, object_pairs_hook=worker_pairs)
    if (
        type(row) is not dict
        or set(row) != set(gpu_status())
        or row["state"] not in ("starting", "running", "failed", "stopped")
        or type(row["reason"]) is not str
        or row["reason"] not in GPU_REASONS
        or bool(row["reason"]) != (row["state"] in ("failed", "stopped"))
        or (row["state"] == "stopped" and row["reason"] != "stop")
        or any(
            type(row[k]) is not int or not old[k] <= row[k] <= 10**9
            for k in ("accepted", "rejected")
        )
        or row["temp_c"] is not None
        and (type(row["temp_c"]) not in (int, float) or not 0 < row["temp_c"] <= 150)
        or row["hashes_per_second"] is not None
        and (
            type(row["hashes_per_second"]) not in (int, float)
            or not 0 < row["hashes_per_second"] < 1e12
        )
    ):
        raise ValueError
    return row


def worker_pairs(pairs):
    unique = dict(pairs)
    if len(unique) != len(pairs):
        raise ValueError
    return unique


class GpuTrial:
    """The CPU controller owns one nested GPU process group and its status pipe."""

    def __init__(self, w, row, body):
        self.w = w
        self.row = row["gpu"]
        self.address = body["address"]
        self.proc = None
        self.buffer = b""
        self.last = w.now()

    def start(self):
        try:
            self.proc = subprocess.Popen(
                ["/usr/bin/python3", "-I", str(ROOT / "gpu_session.py")],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                bufsize=0,
                env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "LANG": "C"},
            )
            os.set_blocking(self.proc.stdout.fileno(), False)
            data = self.address.encode() + b"\n"
            if self.proc.stdin.write(data) != len(data):
                raise OSError
        except (OSError, subprocess.SubprocessError):
            self.finish("failed", "runtime")
        finally:
            self.address = None

    def read_status(self, proc):
        data = proc.stdout.read(4096)
        if data == b"":
            return False
        if data:
            self.buffer += data
            while b"\n" in self.buffer:
                line, self.buffer = self.buffer.split(b"\n", 1)
                if len(line) > 512 or self.row["state"] in ("stopped", "failed"):
                    raise ValueError
                self.row.update(sanitize_report(line, self.row))
                self.last = self.w.now()
            if len(self.buffer) > 512:
                raise ValueError
        return True

    def update(self):
        if self.proc is None:
            return
        try:
            alive = self.read_status(self.proc)
            if not alive or self.row["state"] in ("stopped", "failed"):
                self.finish("failed", "runtime")
            elif self.w.now() - self.last > 15:
                self.finish("failed", "timeout")
        except (OSError, TypeError, ValueError, RecursionError):
            self.finish("failed", "protocol")

    def finish(self, state, reason):
        proc, self.proc = self.proc, None
        if proc is None:
            if self.row["state"] not in ("stopped", "failed", "completed"):
                self.row.update(state="failed", reason="runtime")
            return
        with contextlib.suppress(OSError):
            proc.stdin.close()
        # Drain any queued replies and wait for the child's explicit final frame.
        # A missing report must never turn a previous speed sample into success.
        deadline = self.w.now() + 1.5
        try:
            for _ in range(8):
                if self.row["state"] in ("stopped", "failed"):
                    break
                left = deadline - self.w.now()
                if left <= 0 or not select.select([proc.stdout], [], [], left)[0]:
                    break
                if not self.read_status(proc):
                    break
        except (OSError, TypeError, ValueError, RecursionError):
            state, reason = "failed", "protocol"
        finally:
            # Keep the leader unreaped until the entire process group stops.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(2)
            proc.stdout.close()
        if self.row["state"] == "failed":
            return
        if state == "completed" and (
            self.row["state"] != "stopped" or self.row["hashes_per_second"] is None or self.buffer
        ):
            state, reason = "failed", "timeout"
        self.row.update(state=state, reason=reason)


@contextlib.contextmanager
def companion(w, row, body):
    if "gpu_token" not in body:
        yield None
        return
    gpu = GpuTrial(w, row, body)
    try:
        gpu.start()
        # The GPU process installs its own child restrictions. Scope XMRig to
        # the original TCP port after spawning the loopback controller.
        tcp_guard()
        yield gpu
    except BaseException:
        gpu.finish("stopped", "stop")
        raise
    else:
        gpu.finish("completed", "")


def grant(w, body):
    try:
        base = w.permit()
        path = ROOT / "pool-permit.json"
        w.private(path)
        extra = json.loads(path.read_bytes(), object_pairs_hook=w.unique)
        if (
            "randomx" not in base["profiles"]
            or type(extra) is not dict
            or set(extra) != {"token", "expires"}
            or type(extra["expires"]) is not int
            or not time.time() < extra["expires"] <= base["expires"]
            or type(extra["token"]) is not str
            or not re.fullmatch("[0-9a-f]{64}", extra["token"])
            or hmac.compare_digest(extra["token"], base["token"])
            or not hmac.compare_digest(extra["token"], body["token"])
            or not w.capacity(base, body["threads"])
        ):
            raise ValueError
        if "gpu_token" in body:
            return w.identity(base), extra["expires"], dual_grant(w, base, extra, body)
        return w.identity(base), extra["expires"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise End("permit") from None


def validate(w, body):
    if (
        type(body) is not dict
        or set(body) not in (FIELDS, FIELDS | {"gpu_token"})
        or body["type"] != "pool_session"
        or body["action"] not in ("check", "start")
        or body["coin"] not in ("POL", "SOL")
        or type(body["trial"]) is not str
        or not w.ID.fullmatch(body["trial"])
        or type(body["token"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", body["token"])
        or type(body["issued"]) is not int
        or abs(time.time_ns() // 1_000_000 - body["issued"]) > 15000
        or type(body["threads"]) is not int
        or body["threads"] not in w.RANDOMX_THREADS
        or (body["threads"] * (2 if body["threads"] <= 6 else 1) > (os.cpu_count() or 0))
        or type(body["minutes"]) is not int
        or body["minutes"] not in (15, 60, 360)
        or type(body["address"]) is not str
    ):
        raise End("invalid")
    address = body["address"]
    if body["action"] == "check":
        if address:
            raise End("invalid")
    elif body["coin"] == "SOL":
        if not re.fullmatch("[1-9A-HJ-NP-Za-km-z]{32,44}", address) or not address.strip("1"):
            raise End("invalid")
    elif not re.fullmatch("0x[0-9a-fA-F]{40}", address) or int(address[2:], 16) == 0:
        raise End("invalid")
    stamp = grant(w, body)
    if stamp[1] - time.time() < body["minutes"] * 60:
        raise End("permit")
    return stamp


def tcp_guard(*, probe=False):
    """Landlock v4, x86-64 Linux. Also block the miner's default cleartext donation fallback."""
    if os.uname().machine != "x86_64" or os.geteuid() == 0:
        raise End("unit")
    syscall = ctypes.CDLL(None).syscall
    syscall.restype = ctypes.c_long
    create, add, restrict = 444, 445, 446
    if syscall(create, None, 0, 1) < 4:
        raise End("unit")
    if probe:
        return
    # linux/landlock.h: handled_access_fs, handled_access_net. CONNECT_TCP = 1 << 1.
    pair = ctypes.c_uint64 * 2
    rules = pair(0, 2)
    fd = syscall(create, ctypes.byref(rules), ctypes.sizeof(rules), 0)
    if fd < 0:
        raise End("unit")
    try:
        port = pair(2, 443)
        if syscall(add, fd, 2, ctypes.byref(port), 0) or syscall(restrict, fd, 0):
            raise End("unit")
    finally:
        os.close(fd)


def safety(w, initial=False):
    try:
        temp = w.temperature()
    except (OSError, ValueError):
        raise End("temperature", "interrupted") from None
    if not 0 < temp < (60 if initial else 75):
        raise End("temperature", "interrupted")
    if not w.headroom():
        raise End("memory", "interrupted")
    if initial and os.getloadavg()[0] > 2:
        raise End("load", "interrupted")


def preflight(w, body):
    stamp = validate(w, body)
    if "gpu_token" in body:
        verify_gpu(w)
    tcp_guard(probe=True)
    try:
        w.check_binary()
    except (ValueError, OSError):
        raise End("binary") from None
    safety(w, initial=True)
    return stamp


@contextlib.contextmanager
def resource(w, probe=False):
    path = w.RUN / "trial.resource"
    try:
        lock = path.open("r" if probe else "a")
    except FileNotFoundError:
        if not probe:
            raise
        yield None
        return
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise End("busy") from None
        yield lock


def replay(w, body, *, commit=False):
    # Called under the same exclusive lock as offline work. No token or address on disk.
    try:
        previous = w.read("pool-last.json")
    except FileNotFoundError:
        previous = {"issued": 0, "trial": "0" * 32}
    if (
        type(previous) is not dict
        or set(previous) != {"issued", "trial"}
        or type(previous["issued"]) is not int
        or type(previous["trial"]) is not str
        or not w.ID.fullmatch(previous["trial"])
        or body["issued"] <= previous["issued"]
        or (previous["issued"] and body["trial"] == previous["trial"])
    ):
        raise End("replay")
    if commit:
        w.write("pool-last.json", dict(issued=body["issued"], trial=body["trial"]))


def unit(body):
    flags = [
        "NoNewPrivileges=yes",
        "SystemCallErrorNumber=EPERM",
        "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX",
        "SystemCallFilter=~@mount @reboot @swap @module @raw-io @debug io_uring_setup io_uring_enter io_uring_register",
        "MemoryMax=5600M" if "gpu_token" in body else "MemoryMax=3800M",
        "MemorySwapMax=0",
        "TasksMax=112" if "gpu_token" in body else "TasksMax=48",
        "Nice=15",
        f"CPUQuota={body['threads'] * 100}%",
        "TimeoutStopSec=2",
        "LimitCORE=0",
        "UMask=0077",
        f"RuntimeMaxSec={body['minutes'] * 60}",
        "Restart=no",
        "KillMode=control-group",
    ]
    return [
        "/usr/bin/systemd-run",
        "--user",
        "--quiet",
        "--collect",
        "--wait",
        "--pipe",
        "--unit=jarvis-compute-pool-" + secrets.token_hex(16),
        *(arg for flag in flags for arg in ("-p", flag)),
        "/usr/bin/python3",
        "-I",
        str(ROOT / "pool_session.py"),
    ]


def emit(row, state, reason=""):
    if (
        "gpu" in row
        and state in ("failed", "interrupted", "stopped")
        and row["gpu"]["state"] not in ("failed", "stopped", "completed")
    ):
        row["gpu"].update(state="stopped", reason="stop")
    packet = json.dumps(dict(row, state=state, reason=reason), allow_nan=False).encode() + b"\n"
    if os.write(sys.stdout.fileno(), packet) != len(packet):
        raise BrokenPipeError


def initial(body):
    trial = body.get("trial") if type(body) is dict else None
    if type(trial) is not str or not re.fullmatch("[0-9a-f]{32}", trial):
        trial = "0" * 32
    row = dict(trial=trial, accepted=0, rejected=0, hashes_per_second=None)
    if type(body) is dict and "gpu_token" in body:
        row["gpu"] = gpu_status()
    return row


def terminate(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(1)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def relay(w, body):
    # The first line was consumed by the forced SSH command. Relay it and later pulses
    # privately through one pipe. Only the supervised child writes to the SSH response.
    deadline = w.now() + body["minutes"] * 60 + 5
    with subprocess.Popen(
        unit(body), stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
    ) as proc:
        try:
            line = json.dumps(body).encode() + b"\n"
            os.set_blocking(proc.stdin.fileno(), False)
            if proc.stdin.write(line) != len(line):
                raise End("unit")
            while proc.poll() is None and w.now() < deadline:
                if not select.select([sys.stdin.buffer], [], [], 0.25)[0]:
                    continue
                chunk = sys.stdin.buffer.read1(FRAME)
                if not chunk or proc.stdin.write(chunk) != len(chunk):
                    break
            proc.stdin.close()
            if proc.wait(timeout=4) != 0:
                raise End("unit")
        except (BrokenPipeError, subprocess.TimeoutExpired):
            raise End("unit") from None
        finally:
            terminate(proc)


def bridge(body):
    row = initial(body)
    try:
        w = worker()
        preflight(w, body)
        with resource(w, probe=True):
            if body["action"] == "check":
                emit(row, "checked")
                return 0
            replay(w, body)
        relay(w, body)
    except End as exc:
        emit(row, exc.state, exc.reason)
    except Exception:
        emit(row, "failed", "unit")
    return 0


def config(body):
    threads = body["threads"]
    return {
        "autosave": False,
        "watch": False,
        "colors": False,
        "title": False,
        "dmi": False,
        "syslog": False,
        "log-file": None,
        "http": {"enabled": False},
        "background": False,
        "print-time": 5,
        "retries": 1,
        "retry-pause": 3600,
        "cpu": {"enabled": True, "huge-pages": False, "priority": 0, "*": {"threads": threads}},
        "randomx": {"init": threads, "rdmsr": False, "wrmsr": False, "numa": False},
        "opencl": {"enabled": False},
        "cuda": {"enabled": False},
        "pools": [
            {
                "url": HOST,
                "algo": "rx/0",
                "tls": True,
                "sni": True,
                "tls-fingerprint": PIN,
                "user": body["coin"] + ":" + body["address"] + ".compute",
                "pass": "x",
                "keepalive": True,
            }
        ],
    }


@contextlib.contextmanager
def launch(w, body, lock):
    fd = os.memfd_create("compute", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        data = json.dumps(config(body), allow_nan=False).encode()
        if os.write(fd, data) != len(data):
            raise End("runtime")
        os.lseek(fd, 0, os.SEEK_SET)
        fcntl.fcntl(
            fd,
            fcntl.F_ADD_SEALS,
            fcntl.F_SEAL_WRITE | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SEAL,
        )
        with (
            tempfile.TemporaryDirectory(dir=w.RUN) as cwd,
            subprocess.Popen(
                # Keep even fallback config lookups in the empty scratch directory.
                [str(w.BINARY), "--data-dir", ".", "--config", f"/proc/self/fd/{fd}"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                pass_fds=(fd, lock.fileno()),
                cwd=cwd,
                env={"HOME": cwd, "PATH": "/usr/bin:/bin", "LANG": "C"},
            ) as proc,
        ):
            try:
                os.set_blocking(proc.stdout.fileno(), False)
                yield proc
            finally:
                terminate(proc)
    finally:
        os.close(fd)


class Monitor:
    """Never forward console text, including provider errors and credentials."""

    def __init__(self, row, started, threads):
        self.row = row
        self.started = started
        self.pulse = started
        self.threads = threads
        self.ready = False
        self.last_pool_activity = self.last_speed = None
        self.donation = self.connected = False
        self.pending = self.pending_log = b""

    @property
    def running(self):
        return self.ready and self.last_pool_activity is not None

    @staticmethod
    def frame(pairs):
        if len(pairs) != 2:
            raise End("protocol")
        return dict(pairs)

    def controls(self, chunk, now):
        if not 0 <= now - self.pulse < LEASE:
            raise End("lease", "interrupted")
        if chunk is None:
            return
        if chunk == b"":
            raise End("disconnect", "interrupted")
        self.pending += chunk
        while b"\n" in self.pending:
            line, self.pending = self.pending.split(b"\n", 1)
            try:
                data = json.loads(line, object_pairs_hook=self.frame)
            except (ValueError, RecursionError):
                raise End("protocol") from None
            if (
                len(line) > 128
                or type(data) is not dict
                or data.get("trial") != self.row["trial"]
                or set(data) != {"trial", "action"}
            ):
                raise End("protocol")
            if data["action"] == "stop":
                raise End("stop", "stopped")
            if data["action"] != "pulse":
                raise End("protocol")
            self.pulse = now
        if len(self.pending) > 128:
            raise End("protocol")

    def output(self, chunk, now):
        if not chunk:
            raise End("connection")
        self.pending_log += chunk
        while b"\n" in self.pending_log:
            line, self.pending_log = self.pending_log.split(b"\n", 1)
            if len(line) > 8192:
                raise End("protocol")
            self.parse(line.decode("ascii", "replace").lower(), now)
        if len(self.pending_log) > 8192:
            raise End("protocol")

    def parse(self, line, now):
        if "failed to verify" in line or "tls error" in line or "certificate" in line:
            raise End("tls")
        if any(
            word in line
            for word in (
                "login error",
                "login failed",
                "login rejected",
                "invalid login",
                "authentication failed",
                "not authorized",
                "invalid user",
                "unauthorized",
                "invalid address",
                "banned",
                "invalid wallet",
            )
        ):
            raise End("login")
        # A rejected Stratum login can be an ordinary JSON-RPC error without
        # the word "login". Only classify it this way before authentication.
        if not self.connected and re.search(r'\berror: "[^"]*", code: -?\d+\b', line):
            raise End("login")
        if any(
            word in line
            for word in (
                "reconnect",
                "no active pools",
                "connect error",
                "dns error",
                "read error",
                "write error",
                "connection reset",
                "connection closed",
                "error:",
            )
        ):
            raise End("connection")
        if "failed to start threads" in line:
            raise End("runtime")
        if "ready threads" in line:
            # CpuBackend logs actual/target workers followed by the number of
            # ways. Our fixed, single-intensity profile requires all three.
            counts = re.search(r"\bcpu\s+ready threads (\d+)/(\d+) \((\d+)\)(?:\s|$)", line)
            if not counts or counts.groups() != (str(self.threads),) * 3:
                raise End("runtime")
            self.ready = True
        elif "dev donate started" in line:
            self.donation = True
        elif "dev donate finished" in line:
            self.donation = False
        elif "use pool " in line:
            if self.connected or "use pool " + HOST + " tls" not in line:
                raise End("tls")
            self.connected = True
        elif "new job from " in line and not self.donation:
            if (
                not self.connected
                or "new job from " + HOST + " " not in line
                or not re.search(r"\balgo rx/0(?:\s|$)", line)
            ):
                raise End("connection")
            self.last_pool_activity = now
        elif match := re.search(r"speed\s+10s/60s/15m\s+([0-9]+(?:\.[0-9]+)?)\s", line):
            rate = float(match[1])
            if self.running and 0 < rate < 1e8:
                self.last_speed = now
                self.row["hashes_per_second"] = rate
        elif not self.donation and self.running:
            share = re.search(r"\b(accepted|rejected) \(\d+/\d+\) diff ", line)
            if share:
                self.row[share[1]] += 1
                if share[1] == "accepted":
                    self.last_pool_activity = now

    def check(self, now):
        if self.last_pool_activity is None:
            if now - self.started >= 30:
                raise End("connection")
        elif not self.ready and now - self.started >= 60:
            raise End("runtime")
        elif now - self.last_pool_activity >= 300 or now - (self.last_speed or self.started) >= 60:
            raise End("stale", "interrupted")


def control_chunk(fd):
    try:
        return os.read(fd, FRAME)
    except BlockingIOError:
        return None


def run(w, body, row, stamp, started, lock):
    monitor = Monitor(row, started, body["threads"])
    fd = sys.stdin.fileno()
    os.set_blocking(fd, False)
    monitor.controls(control_chunk(fd), w.now())
    deadline = started + body["minutes"] * 60 - 3
    next_send = started + 2
    observed = started
    ticks, idle = w.cpu_times()
    with companion(w, row, body) as gpu, launch(w, body, lock) as proc:
        while True:
            now = w.now()
            monitor.controls(control_chunk(fd), now)
            if grant(w, body) != stamp:
                raise End("permit", "interrupted")
            safety(w)
            if gpu is not None:
                gpu.update()
            if now - observed >= 2:
                total, unused = w.cpu_times()
                limit = (body["threads"] + 1.5) / (os.cpu_count() or 1)
                if (
                    total <= ticks
                    or not 0 <= unused - idle <= total - ticks
                    or 1 - (unused - idle) / (total - ticks) > limit
                ):
                    raise End("load", "interrupted")
                observed, ticks, idle = now, total, unused
            chunk = proc.stdout.read(16384)
            if chunk is not None:
                monitor.output(chunk, now)
            if proc.poll() is not None:
                raise End("connection")
            monitor.check(now)
            if now >= deadline:
                break
            if now >= next_send:
                emit(row, "running" if monitor.running else "starting")
                next_send = now + 2
            time.sleep(0.25)
    monitor.controls(control_chunk(fd), w.now())
    if grant(w, body) != stamp:
        raise End("permit", "interrupted")


def read_start(w):
    frame = bytearray()
    while len(frame) < FRAME:
        byte = os.read(sys.stdin.fileno(), 1)
        if byte == b"\n":
            return json.loads(frame, object_pairs_hook=w.unique)
        if not byte:
            break
        frame.extend(byte)
    raise End("protocol")


def supervise():
    os.umask(0o077)
    row = initial({})
    try:
        if len(sys.argv) != 1 or not re.search(
            r"/jarvis-compute-pool-[0-9a-f]{32}\.service$",
            Path("/proc/self/cgroup").read_text().strip(),
        ):
            raise End("unit")
        os.set_blocking(sys.stdout.fileno(), False)
        signal.alarm(6)
        w = worker()
        body = read_start(w)
        signal.alarm(0)
        row = initial(body)
        started = w.now()
        with resource(w) as lock:
            stamp = preflight(w, body)
            if body["action"] != "start":
                raise End("invalid")
            if "gpu_token" not in body:
                tcp_guard()
            replay(w, body, commit=True)
            emit(row, "starting")
            run(w, body, row, stamp, started, lock)
        emit(row, "completed")
    except End as exc:
        emit(row, exc.state, exc.reason)
    except BrokenPipeError:
        return
    except Exception:
        emit(row, "failed", "runtime")


if __name__ == "__main__":
    supervise()
