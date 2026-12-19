"""One laptop GPU test or reviewed trial, supervised through a private pipe."""

import contextlib
import json
import os
import re
import runpy
import select
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

STAGE = Path(__file__).resolve().parent
# Isolated Python omits the script directory from sys.path. Only load staged files.
gpu = SimpleNamespace(**runpy.run_path(str(STAGE / "gpu_session.py")))
bench = SimpleNamespace(**runpy.run_path(str(STAGE / "gpu_benchmark.py")))
COMPUTE = "20"
DURATION = 60
SENSOR = [
    "/usr/bin/nvidia-smi",
    "--query-gpu=name,compute_cap,temperature.gpu,utilization.gpu,memory.free,memory.total",
    "--format=csv,noheader,nounits",
]


def parent(wait=0):
    # The controller keeps the write end open for exactly one job. There
    # are no follow-up commands, so any readability (even EOF) means stop.
    if select.select([0], [], [], wait)[0]:
        raise gpu.Halt("stop")


def request():
    status = Path("/proc/self/status").read_text()
    if (
        len(sys.argv) != 1
        or not os.geteuid()
        or not sys.flags.isolated
        or not re.search(r"^NoNewPrivs:\s*1$", status, re.M)
        or not re.search(r"^Seccomp:\s*2$", status, re.M)
        or not re.fullmatch(
            r"0::/(?:[^/\n]+/)*jarvis-spare-[0-9a-f]{32}\.service\n?",
            Path("/proc/self/cgroup").read_text(),
        )
    ):
        raise gpu.Halt("permit")
    # Avoid buffered read-ahead concealing an extra request from select.
    deadline = gpu.clock() + 6
    line = bytearray()
    while b"\n" not in line:
        wait = deadline - gpu.clock()
        if wait <= 0 or not select.select([0], [], [], wait)[0]:
            raise gpu.Halt("timeout")
        data = os.read(0, 257 - len(line))
        if not data:
            raise gpu.Halt("stop")
        line.extend(data)
        if len(line) > 256:
            raise gpu.Halt("protocol")
    if not line.endswith(b"\n") or line.count(b"\n") != 1:
        raise gpu.Halt("protocol")
    try:
        obj = json.loads(line.decode("ascii"), object_pairs_hook=gpu.unique)
    except ValueError:
        raise gpu.Halt("protocol") from None
    if (
        type(obj) is not dict
        or set(obj) != {"kind", "cpus", "address"}
        or obj["cpus"] != []
        or obj["kind"] not in ("test", "pool")
        or type(obj["address"]) is not str
    ):
        raise gpu.Halt("protocol")
    address = obj["address"]
    if obj["kind"] == "test":
        if address:
            raise gpu.Halt("protocol")
    elif (
        not re.fullmatch("0x[0-9a-fA-F]{40}", address)
        or int(address[2:], 16) <= 0xFFFF
        or len(set(address[2:].lower())) == 1
    ):
        raise gpu.Halt("protocol")
    parent()
    return obj


def sensor_report():
    # Waking a sleeping laptop GPU can take seconds. Never wait that long
    # to react to a closed control pipe, even during the first reading.
    deadline = gpu.clock() + 4
    with subprocess.Popen(
        SENSOR,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
        env=bench.ENV,
        cwd="/",
    ) as proc:
        try:
            while (code := proc.poll()) is None:
                left = deadline - gpu.clock()
                if left <= 0:
                    raise gpu.Halt("sensor")
                parent(min(left, 0.05))
            raw = proc.stdout.read(193)
            if code or len(raw) > 192:
                raise gpu.Halt("sensor")
            return raw
        finally:
            if proc.poll() is None:
                proc.kill()


class Laptop:
    def __init__(self, guard):
        self.guard = guard
        self.active = 0

    def sensor(self, initial=False):
        parent()
        try:
            if not self.guard._plugged_in() or self.guard._available_kib() < 10 * 1024**2:
                raise gpu.Halt("load")
            if not 0 < self.guard._temperature() < 75000:
                raise gpu.Halt("temperature")
            fields = sensor_report().decode("ascii").splitlines()
            if len(fields) != 1:
                raise ValueError
            name, cap, temp, load, free, total = (x.strip() for x in fields[0].split(","))
            if not all(x.isdecimal() for x in (temp, load, free, total)):
                raise ValueError
            temp, load, free, total = map(int, (temp, load, free, total))
        except (OSError, ValueError, bench.Abort, subprocess.SubprocessError):
            raise gpu.Halt("sensor") from None
        parent()
        if (
            name != "NVIDIA GeForce RTX 4050 Laptop GPU"
            or cap != "8.9"
            or not 6140 <= total <= 6144
        ):
            raise gpu.Halt("unsupported")
        if not 0 < temp < 120 or load > 100 or free > total:
            raise gpu.Halt("sensor")
        if temp >= (48 if initial else 75):
            raise gpu.Halt("temperature")
        if free < (4608 if initial else 3072) or initial and load >= 20:
            raise gpu.Halt("load")
        self.active += load >= 20
        return temp


def average(code, output, elapsed):
    clean = re.sub(rb"\x1b\[[0-9;]*m", b"", output.lower())
    if (
        code
        or not DURATION - 0.5 <= elapsed <= DURATION + 10
        or any(
            word not in clean
            for word in (b"benchmark", b"quantus", b"4050", b"1.0.14", b"compute limit")
        )
        or re.search(
            rb"error|failed|paused|unsupported|not supported|stratum|connecting|unauthorized|not applied|overheat|login",
            clean,
        )
    ):
        raise gpu.Halt("runtime")
    # WildRig reports an initial 0.000 H/s while warming the first
    # interval. Ignore that first field only, never an in-run outage.
    if (
        warmup := re.search(rb"\b10s:[ \t]*0\.000[ \t]+h/s\b", clean)
    ) and warmup.start() == clean.find(b"10s:"):
        clean = clean[: warmup.start()] + clean[warmup.end() :]
    # GPU rows duplicate the rolling total. Only count the 10-second totals.
    rates = [
        float(x) for x in re.findall(rb"\b10s:[ \t]*(\d{1,4}(?:\.\d{1,6})?)[ \t]*mh/s\b", clean)
    ]
    if (
        not 3 <= len(rates) <= 35
        or clean.count(b"10s:") != len(rates)
        or not 0 < min(rates) <= max(rates) < 200
    ):
        raise gpu.Halt("protocol")
    return round(sum(rates) * 1e6 / len(rates), 1)


def benchmark(row, laptop):
    bench.check_isolation()
    row.update(state="starting", temp_c=laptop.sensor(initial=True))
    gpu.send_status(row)
    command = list(bench.WILDRIG)
    command[0] = str(gpu.BINARY)
    command[command.index("--benchmark-timeout") + 1] = str(DURATION)
    command[command.index("--gpu-limit-compute") + 1] = COMPUTE
    next_reading = 0

    def monitor():
        nonlocal next_reading
        parent()
        now = gpu.clock()
        if now >= next_reading:
            row["temp_c"] = max(row["temp_c"], laptop.sensor())
            gpu.send_status(row)
            next_reading = now + 0.9

    with tempfile.TemporaryDirectory(dir="/tmp") as home:
        env = dict(
            bench.ENV, HOME=home, TMPDIR=home, CUDA_VISIBLE_DEVICES="0", CUDA_CACHE_DISABLE="1"
        )
        started = gpu.clock()
        # Supplying a monitor makes capture install confine(home) before
        # exec. That also repeats the offline socket checks in the child.
        code, output = bench.capture(command, env, home, DURATION + 10, 131072, monitor)
        elapsed = gpu.clock() - started
    row["temp_c"] = max(row["temp_c"], laptop.sensor())
    if laptop.active < 2:
        raise gpu.Halt("load")
    row["hashes_per_second"] = average(code, output, elapsed)


def main():
    os.umask(0o077)
    row = gpu.empty()
    try:
        os.set_blocking(1, False)
        obj = request()
        laptop = Laptop(SimpleNamespace(**runpy.run_path(str(STAGE / "guard.py"))))
        gpu.check_binary()
        if obj["kind"] == "test":
            benchmark(row, laptop)
        else:
            profile = SimpleNamespace(sensor=laptop.sensor, compute=COMPUTE)
            gpu.serve(row, obj["address"], profile=profile)
            if row["state"] != "running" or not row["hashes_per_second"]:
                raise gpu.Halt("timeout")
        parent()
        row.update(state="completed", reason="")
    except gpu.Halt as exc:
        row.update(state="failed", reason=str(exc) if str(exc) in gpu.REASONS else "runtime")
    except bench.Abort as exc:
        row.update(state="failed", reason="timeout" if str(exc) == "timeout" else "runtime")
    except Exception:
        row.update(state="failed", reason="runtime")
    with contextlib.suppress(OSError, gpu.Halt):
        gpu.send_status(row)
    return int(row["state"] != "completed")


if __name__ == "__main__":
    sys.exit(main())
