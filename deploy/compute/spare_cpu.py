"""One supervised, low-priority host CPU job. No scheduler or standalone mode."""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import runpy
import select
import signal
import socket
import stat
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

STAGE = Path(__file__).resolve().parent
BINARY = STAGE / "xmrig"
DIGEST = "d4eeeea12d4c0f2e9e5c1e5421c7993f2627af00521465c9ad942457e519888c"
REASONS = {
    "invalid",
    "unit",
    "binary",
    "load",
    "temperature",
    "memory",
    "disconnect",
    "protocol",
    "runtime",
    "tls",
    "login",
    "connection",
    "stale",
}


class Halt(Exception):
    pass


def now():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def supervised():
    status = Path("/proc/self/status").read_text()
    if (
        os.geteuid() == 0
        or not sys.flags.isolated
        or len(sys.argv) != 1
        or not re.search(r"^NoNewPrivs:\s*1$", status, re.M)
        or not re.search(r"^Seccomp:\s*2$", status, re.M)
        or not re.search(
            r"/jarvis-spare-[a-f0-9]{32}\.service$", Path("/proc/self/cgroup").read_text().strip()
        )
    ):
        raise Halt("unit")


def check_binary():
    with os.fdopen(os.open(BINARY, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        info = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o500
            or info.st_size != 9934136
            or hashlib.file_digest(f, "sha256").hexdigest() != DIGEST
        ):
            raise Halt("binary")


def packet():
    def unique(pairs):
        doc = dict(pairs)
        if len(doc) != len(pairs):
            raise ValueError
        return doc

    raw = b""
    deadline = now() + 5
    while b"\n" not in raw:
        left = deadline - now()
        if left <= 0 or not select.select([0], [], [], left)[0]:
            raise Halt("disconnect")
        chunk = os.read(0, 257 - len(raw))
        if not chunk:
            raise Halt("disconnect")
        raw += chunk
        if len(raw) > 256:
            raise Halt("invalid")
    try:
        body = json.loads(raw.decode("ascii"), object_pairs_hook=unique)
        if (
            not raw.endswith(b"\n")
            or raw.count(b"\n") != 1
            or type(body) is not dict
            or set(body) != {"kind", "cpus", "address"}
        ):
            raise ValueError
        mode, cpus, address = body["kind"], body["cpus"], body["address"]
        if (
            mode not in ("test", "pool")
            or type(cpus) is not list
            or len(cpus) not in (1, 2)
            or any(type(cpu) is not int or not 0 <= cpu < 4096 for cpu in cpus)
            or sorted(set(cpus)) != cpus
            or type(address) is not str
            or (mode == "test" and address)
            or (
                mode == "pool"
                and (
                    not re.fullmatch(r"0x[0-9a-fA-F]{40}", address)
                    or int(address[2:], 16) <= 65535
                    or len(set(address[2:].lower())) == 1
                )
            )
        ):
            raise ValueError
        return tuple(cpus), address
    except (ValueError, RecursionError):
        raise Halt("invalid") from None


def connected(seconds=0):
    # No further commands exist. EOF and unexpected bytes both revoke the job.
    if select.select([0], [], [], seconds)[0]:
        raise Halt("disconnect")


def isolated():
    for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
        try:
            with socket.socket(family):
                raise Halt("unit")
        except PermissionError:
            continue


def safety(guard, cpus, initial=False):
    if guard.efficiency_cpus() != cpus or os.sched_getaffinity(0) != set(cpus):
        raise Halt("unit")
    if not guard._plugged_in():
        raise Halt("load")
    if guard._available_kib() < 10 * 1024**2:
        raise Halt("memory")
    temp = guard._temperature()
    if not 0 < temp < (65000 if initial else 75000):
        raise Halt("temperature")
    return temp / 1000


def sealed_config(pool, address, threads):
    config = pool.config(dict(coin="POL", address=address, threads=threads))
    config["pools"][0]["user"] = "POL:" + address + ".computeLaptop"
    data = json.dumps(config, allow_nan=False).encode()
    fd = os.memfd_create("compute", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        if os.write(fd, data) != len(data):
            raise Halt("runtime")
        os.lseek(fd, 0, os.SEEK_SET)
        fcntl.fcntl(
            fd,
            fcntl.F_ADD_SEALS,
            fcntl.F_SEAL_WRITE | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SEAL,
        )
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextlib.contextmanager
def launch(pool, address, threads):
    with contextlib.ExitStack() as stack:
        cwd = stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp"))
        fds = ()
        if address:
            pool.tcp_guard()
            fd = sealed_config(pool, address, threads)
            stack.callback(os.close, fd)
            fds = (fd,)
            args = ["--data-dir", ".", "--config", f"/proc/self/fd/{fd}"]
        else:
            isolated()
            args = [
                "--bench=1M",
                f"--threads={threads}",
                f"--randomx-init={threads}",
                "--randomx-wrmsr=-1",
                "--no-huge-pages",
                "--no-dmi",
                "--randomx-no-numa",
                "--cpu-priority=0",
                "--print-time=5",
                "--no-color",
            ]
        connected()
        with subprocess.Popen(
            [str(BINARY), *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            cwd=cwd,
            pass_fds=fds,
            env=dict(HOME=cwd, PATH="/usr/bin:/bin", LANG="C"),
        ) as proc:
            try:
                os.set_blocking(proc.stdout.fileno(), False)
                yield proc
            finally:
                pool.terminate(proc)
            if proc.returncode not in (0, -signal.SIGTERM, 128 + signal.SIGTERM):
                raise Halt("runtime")


class Benchmark:
    def __init__(self, row):
        self.row = row
        self.data = b""
        self.rates = []

    def output(self, chunk, tick):
        self.data += chunk
        if len(self.data) > 131072 or b"stratum" in self.data.lower():
            raise Halt("protocol")
        if b"benchmark hashes 1M algo rx/0" in self.data:
            self.rates = [
                float(value)
                for value in re.findall(
                    rb"speed\s+10s/60s/15m\s+([0-9]+(?:\.[0-9]+)?)\s", self.data
                )
            ]
            if any(not 0 < rate < 1e6 for rate in self.rates):
                raise Halt("protocol")
            if self.rates:
                self.row["hashes_per_second"] = self.rates[-1]

    def finish(self):
        if len(self.rates) < 3:
            raise Halt("stale")
        self.row["hashes_per_second"] = round(statistics.mean(self.rates), 1)


def emit(row, state, reason=""):
    data = json.dumps(dict(row, state=state, reason=reason), allow_nan=False).encode() + b"\n"
    if os.write(1, data) != len(data):
        raise BrokenPipeError


def run(row, guard, pool, cpus, address):
    start = previous = now()
    # Reserve time to reap the child before the outer service deadline.
    end = start + (897 if address else 108)
    row["temp_c"] = safety(guard, cpus, initial=True)
    check_binary()
    connected()
    emit(row, "starting")
    next_sample = start + 1
    threads = len(cpus)
    monitor = pool.Monitor(row, start, threads) if address else Benchmark(row)
    with launch(pool, address, threads) as child:
        while True:
            tick = now()
            if not 0 <= tick - previous < 5:
                raise Halt("stale")
            previous = tick
            chunk = child.stdout.read(16384)
            if chunk == b"" or child.poll() is not None:
                raise Halt("runtime")
            if chunk:
                monitor.output(chunk, tick)
            if address:
                # On an efficiency core, initializing RandomX can take over a minute.
                # Keep the ordinary pool connection timeout and stale-speed checks.
                if (
                    monitor.last_pool_activity is None
                    or monitor.last_speed is not None
                    or tick - start >= 90
                ):
                    monitor.check(tick)
                if (row["hashes_per_second"] or 0) >= 1e6:
                    row["hashes_per_second"] = None
                    raise Halt("protocol")
            if tick >= next_sample or tick >= end:
                row["temp_c"] = safety(guard, cpus)
                state = "running" if row["hashes_per_second"] is not None else "starting"
                emit(row, state)
                next_sample += 1
            if tick >= end:
                break
            connected(min(0.2, end - tick))
    connected()
    if not address:
        monitor.finish()
    if not row["hashes_per_second"]:
        raise Halt("stale")


def main():
    os.umask(0o077)
    row = dict(hashes_per_second=None, accepted=0, rejected=0, temp_c=None)
    state, reason = "failed", "runtime"
    try:
        os.set_blocking(1, False)
        supervised()
        cpus, address = packet()
        guard = SimpleNamespace(**runpy.run_path(str(STAGE / "guard.py")))
        pool = SimpleNamespace(**runpy.run_path(str(STAGE / "pool_session.py")))
        try:
            run(row, guard, pool, cpus, address)
        except pool.End as error:
            raise Halt(error.reason) from None
        state, reason = "completed", ""
    except Halt as error:
        if str(error) in REASONS:
            reason = str(error)
    except Exception:
        pass
    with contextlib.suppress(OSError):
        emit(row, state, reason)


if __name__ == "__main__":
    main()
