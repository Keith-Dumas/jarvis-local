"""One isolated, synthetic Quantus CUDA benchmark. Invoked only by the staging unit."""

import errno
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

STAGE = Path(__file__).resolve().parent
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
COMMAND = [
    str(STAGE / "quantus-miner"),
    "benchmark",
    "--cuda-gpu",
    "--gpu-devices",
    "1",
    "--cpu-workers",
    "0",
    "--gpu-batch-size",
    "1000000",
    "--duration",
    "10",
]
WILDRIG = [
    str(STAGE / "wildrig-ng"),
    "--algo",
    "quantus",
    "--benchmark-timeout",
    "10",
    "--gpu-list",
    "0",
    "--gpu-no-opencl",
    "--gpu-temp-limit",
    "75",
    "--gpu-temp-resume",
    "55",
    "--gpu-limit-compute",
    "50",
    "--quantus-kernel",
    "1",
    "--ui-plain",
    "--ui-no-color",
    "--ui-print-time",
    "2",
]
SENSOR = [
    "/usr/bin/nvidia-smi",
    "--query-gpu=compute_cap,temperature.gpu,utilization.gpu,memory.free",
    "--format=csv,noheader,nounits",
]


class Abort(Exception):
    """Only fixed local reason codes may cross the unit boundary."""


def check_isolation():
    for family in (socket.AF_INET, socket.AF_INET6, socket.AF_PACKET):
        try:
            with socket.socket(family):
                raise Abort("isolation")
        except PermissionError:
            pass
        except OSError as exc:
            if exc.errno != errno.EAFNOSUPPORT:
                raise Abort("isolation") from None


def confine(home, *, relay_port=None):
    """Confine the single-threaded child before exec. The offline path has no TCP rules."""
    import ctypes

    if os.uname().machine != "x86_64" or os.geteuid() == 0:
        raise Abort("isolation")
    status = Path("/proc/self/status").read_text()
    if not all(
        re.search("^" + item + ":\\s*0+$", status, re.M) for item in ("CapEff", "CapPrm", "CapAmb")
    ) or not re.search(r"^NoNewPrivs:\s*1$", status, re.M):
        raise Abort("isolation")
    call = ctypes.CDLL(None).syscall
    call.restype = ctypes.c_long
    if call(444, None, 0, 1) < 6:
        raise Abort("isolation")
    # linux/landlock.h ABI 6. Control filesystem, TCP, abstract IPC and signals.
    bits = (ctypes.c_uint64 * 3)((1 << 16) - 1, 3, 3)
    fd = call(444, ctypes.byref(bits), ctypes.sizeof(bits), 0)
    if fd < 0:
        raise Abort("isolation")

    def allow(path, mask):
        handle = os.open(path, os.O_PATH | os.O_CLOEXEC)
        try:
            rule = (ctypes.c_uint64 * 2)(mask, handle)
            if call(445, fd, 1, ctypes.byref(rule), 0):
                raise Abort("isolation")
        finally:
            os.close(handle)

    try:
        execute, write, read, listing, ioctl = 1, 2, 4, 8, 1 << 15
        executable_dir = STAGE if relay_port is None else STAGE / "dual"
        for path in ("/usr/lib", "/usr/lib64", executable_dir):
            if os.path.exists(path):
                allow(path, execute | read | listing)
        for path in ("/sys", "/proc/driver/nvidia", "/proc/self", "/proc/sys/kernel"):
            allow(path, read | listing)
        for path in (
            "/etc/ld.so.cache",
            "/proc/cpuinfo",
            "/proc/devices",
            "/proc/meminfo",
            "/proc/stat",
            "/proc/version",
            "/dev/urandom",
            "/dev/random",
        ):
            allow(path, read)
        allow("/proc/sys/vm/mmap_min_addr", read)
        # cuInit needs to name its own driver threads under task/<tid>/comm.
        allow("/proc/self/task", write | 1 << 14)
        for path in (
            "/dev/null",
            "/dev/zero",
            "/dev/nvidia0",
            "/dev/nvidiactl",
            "/dev/nvidia-uvm",
            "/dev/nvidia-uvm-tools",
            "/dev/nvidia-modeset",
        ):
            allow(path, read | write | ioctl)
        # Only this temporary directory can contain newly created files.
        allow(home, read | listing | write | sum(1 << pos for pos in (4, 5, 7, 8, 9, 12, 13, 14)))
        if relay_port is not None:
            if type(relay_port) is not int or not 1024 <= relay_port <= 65535:
                raise Abort("isolation")
            # The stock miner also contacts its signed fee list over HTTPS.
            # DNS is forced to TCP so datagrams can stay blocked.
            for path in (
                "/etc/hosts",
                "/etc/nsswitch.conf",
                "/etc/resolv.conf",
                "/etc/host.conf",
                "/etc/gai.conf",
                "/etc/ssl/certs/ca-certificates.crt",
            ):
                if os.path.exists(path):
                    allow(path, read)
            for port in (relay_port, 53, 443):
                rule = (ctypes.c_uint64 * 2)(2, port)
                if call(445, fd, 2, ctypes.byref(rule), 0):
                    raise Abort("isolation")
        if call(446, fd, 0):
            raise Abort("isolation")
    finally:
        os.close(fd)
    if relay_port is None:
        check_isolation()
    for forbidden in ("/etc/passwd", Path.home(), executable_dir.parent):
        try:
            check = os.open(forbidden, os.O_RDONLY)
        except (PermissionError, FileNotFoundError):
            continue
        else:
            os.close(check)
            raise Abort("isolation")


def capture(command, env, cwd, timeout, limit, monitor=None):
    """Bound output during execution as well as after the process exits."""
    deadline = time.monotonic() + timeout
    output = bytearray()
    with subprocess.Popen(
        command,
        env=env,
        # This single-threaded supervisor never executes the benchmark unless
        # its child has installed Landlock. nvidia-smi stays outside that child.
        preexec_fn=(lambda: confine(cwd)) if monitor else None,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
    ) as child:
        try:
            os.set_blocking(child.stdout.fileno(), False)
            while time.monotonic() < deadline:
                code = child.poll()
                data = child.stdout.read(limit + 1 - len(output))
                if data:
                    output.extend(data)
                    if len(output) > limit:
                        raise Abort("output_limit")
                elif code is not None:
                    return code, bytes(output)
                if code is None:
                    if monitor:
                        monitor()
                    time.sleep(0.35 if monitor else 0.02)
            raise Abort("timeout")
        finally:
            if child.poll() is None:
                child.kill()


def sensor(initial=False):
    try:
        code, report = capture(SENSOR, ENV, "/", 1, 128)
    except (OSError, Abort, subprocess.SubprocessError):
        raise Abort("gpu_sensor") from None
    row = re.fullmatch(rb"(\d+\.\d+), *(\d+), *(\d+), *(\d+)\r?\n?", report)
    if code or not row:
        raise Abort("gpu_sensor")
    if row[1] != b"6.1":
        raise Abort("gpu_unsupported")
    temp, load, free = map(int, row.groups()[1:])
    if not 0 < temp or load > 100 or free > 6144:
        raise Abort("gpu_sensor")
    if temp >= (65 if initial else 78):
        raise Abort("gpu_temperature")
    if free < (640 if initial else 256):
        raise Abort("gpu_memory")
    if initial and load >= 20:
        raise Abort("gpu_busy")
    return temp, load, free


def parse(code, output):
    # The CLI may finish successfully with partial results after a CUDA worker fails.
    if code or re.search(rb"ERROR|panicked|device lost|failed|out of memory", output, re.I):
        lower = output.lower()
        if b"out of memory" in lower or b"out_of_memory" in lower:
            raise Abort("gpu_memory")
        if b"nvrtc" in lower:
            raise Abort("nvrtc")
        if b"cuda" in lower:
            raise Abort("cuda")
        raise Abort("benchmark_failed")
    required = (
        b"CPU Workers: 0 (Available: ",
        b"GPU Devices: 1\n",
        b"GPU batch size: 1000000 nonces\n",
        b"Duration: 10 seconds\n",
        b"Benchmark completed!",
    )
    summary = re.findall(
        rb"^Total time: (\d{1,2}\.\d{2})s\nTotal hashes: (\d{1,18})\n"
        rb"Average rate: (\d{1,12}(?:\.\d{2})?)([KM]?) H/s$",
        output,
        re.M,
    )
    if len(summary) != 1 or any(output.count(field) != 1 for field in required):
        raise Abort("invalid_result")
    seconds, total, rate, suffix = summary[0]
    elapsed = float(seconds)
    average = float(rate) * {b"": 1, b"K": 1000, b"M": 1000000}[suffix]
    if not 10 <= elapsed <= 25 or not 0 < average <= 10**12:
        raise Abort("invalid_result")
    if abs(int(total) / elapsed - average) > max(1, average * 0.01):
        raise Abort("invalid_result")
    return average, elapsed


def wildrig_rate(code, output, elapsed):
    # Only the rolling totals from a single-GPU offline sample count. GPU
    # lines repeat the same number, so never sum or count them separately.
    clean = re.sub(rb"\x1b\[[0-9;]*m", b"", output.lower())
    if (
        code
        or not 9.5 <= elapsed <= 15
        or any(
            word not in clean
            for word in (b"benchmark", b"quantus", b"1060", b"1.0.14", b"compute limit")
        )
        or re.search(
            rb"error|failed|paused|unsupported|not supported|stratum|connecting|unauthorized|not applied|overheat",
            clean,
        )
    ):
        raise Abort("benchmark_failed")
    rates = [float(x) for x in re.findall(rb"\b10s:\s*(\d{1,4}(?:\.\d{1,6})?)\s*mh/s\b", clean)]
    if not 3 <= len(rates) <= 7 or not 0 < min(rates) <= max(rates) < 200:
        raise Abort("invalid_result")
    return round(sum(rates) * 1e6 / len(rates), 1)


def benchmark():
    check_isolation()
    peak, _, minimum = sensor(initial=True)
    wildrig = (STAGE / "wildrig-ng").is_file()
    if wildrig and peak >= 48:
        raise Abort("gpu_temperature")
    active = 0

    def monitor():
        nonlocal peak, minimum, active
        temp, load, free = sensor()
        if wildrig and temp >= 75:
            raise Abort("gpu_temperature")
        peak = max(peak, temp)
        minimum = min(minimum, free)
        active += load >= 20

    with tempfile.TemporaryDirectory(dir="/tmp") as home:
        env = dict(
            ENV,
            HOME=home,
            LD_LIBRARY_PATH=str(STAGE),
            CUDA_VISIBLE_DEVICES="0",
            CUDA_CACHE_DISABLE="1",
            RUST_LOG="error",
            RUST_LOG_STYLE="never",
        )
        if wildrig:
            env["TMPDIR"] = home
            started = time.monotonic()
            code, output = capture(WILDRIG, env, home, 21, 98304, monitor)
            elapsed = round(time.monotonic() - started, 2)
            rate = wildrig_rate(code, output, elapsed)
        else:
            rate, elapsed = parse(*capture(COMMAND, env, home, 25, 32768, monitor))
    monitor()
    if active < 2:
        raise Abort("gpu_inactive")
    return {
        "hashes_per_second": rate,
        "peak_gpu_c": float(peak),
        "elapsed_s": elapsed,
        "min_free_mib": minimum,
    }


def main():
    try:
        if len(sys.argv) != 1:
            raise Abort("invalid_request")
        result = benchmark()
    except subprocess.SubprocessError:
        result = {"error": "isolation"}
    except Abort as exc:
        result = {"error": str(exc)}
    except Exception:
        result = {"error": "benchmark_failed"}
    print(json.dumps(result, allow_nan=False), flush=True)
    return int("error" in result)


if __name__ == "__main__":
    sys.exit(main())
