"""Restricted SSH endpoint and isolated, lease-bound offline CPU samples."""

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import runpy
import signal
import socket
import stat
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

ROOT = Path.home() / ".local/share/jarvis-compute"
RUN = ROOT / "run"
BINARY = ROOT / "xmrig"
DIGEST = "d4eeeea12d4c0f2e9e5c1e5421c7993f2627af00521465c9ad942457e519888c"
LEASE = 15
DURATION = {"randomx": 74, "compression": 15, "gpu-copy": 8}
MAX_SECONDS = {"randomx": 90, "compression": 30, "gpu-copy": 25}
MEMORY_MIB = {"randomx": 3800, "compression": 256, "gpu-copy": 512}
MAX_OUTPUT = 131072
MAX_REQUEST = 1024
ACTIVE = ("starting", "running", "stopping")
ID = re.compile("[a-f0-9]{32}")


def private(path, folder=False, limit=4096):
    s = path.lstat()
    check = stat.S_ISDIR if folder else stat.S_ISREG
    mode = 0o700 if folder else 0o600
    if not check(s.st_mode) or s.st_uid != os.getuid() or stat.S_IMODE(s.st_mode) != mode:
        raise ValueError
    if not folder and (s.st_nlink != 1 or s.st_size > limit):
        raise ValueError


def unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


class Expired(ValueError):
    pass


def _base_permit():
    for folder in (ROOT, RUN):
        private(folder, True)
    path = ROOT / "permit.json"
    private(path)
    obj = json.loads(path.read_bytes(), object_pairs_hook=unique)
    if (
        type(obj) is not dict
        or set(obj) != {"token", "expires", "profiles"}
        or type(obj["expires"]) is not int
        or type(obj["profiles"]) is not list
        or "compression" not in obj["profiles"]
        or any(type(p) is not str or p not in MAX_SECONDS for p in obj["profiles"])
        or len(set(obj["profiles"])) != len(obj["profiles"])
        or type(obj["token"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", obj["token"])
    ):
        raise ValueError
    if time.time() >= obj["expires"]:
        raise Expired
    return obj


def permit():
    obj = _base_permit()
    # This includes malformed or stale markers. Only the separately authenticated
    # switch may release the reservation after confirming that AI has stopped.
    try:
        (RUN / "ai-role.json").lstat()
    except FileNotFoundError:
        return obj
    raise ValueError


def now():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def write(name, data):
    with tempfile.NamedTemporaryFile(dir=RUN, mode="w", delete=False) as out:
        json.dump(data, out, allow_nan=False)
    os.replace(out.name, RUN / name)


def read(name):
    path = RUN / name
    private(path)
    return json.loads(path.read_bytes())


@contextlib.contextmanager
def guard():
    with (RUN / "trial.guard").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _unit(trial, threads, profile):
    flags = [
        "NoNewPrivileges=yes",
        "SystemCallFilter=~@network-io @mount @reboot @swap @module @raw-io @debug",
        "SystemCallErrorNumber=EPERM",
        "RestrictAddressFamilies=AF_UNIX",
        f"MemoryMax={MEMORY_MIB[profile]}M",
        "MemorySwapMax=0",
        f"CPUQuota={100 * threads}%",
        "TasksMax=48",
        "Nice=15",
        f"RuntimeMaxSec={MAX_SECONDS[profile]}",
        "TimeoutStopSec=2",
        "LimitCORE=0",
        "UMask=0077",
    ]
    return [
        "/usr/bin/systemd-run",
        "--user",
        "--quiet",
        "--no-block",
        "--collect",
        "--unit=jarvis-compute-" + trial,
        *(arg for flag in flags for arg in ("-p", flag)),
        "/usr/bin/python3",
        "-I",
        str(ROOT / "worker.py"),
        trial,
    ]


def check_binary():
    s = BINARY.lstat()
    if (
        not stat.S_ISREG(s.st_mode)
        or s.st_nlink != 1
        or s.st_uid != os.getuid()
        or s.st_mode & 0o7777 != 0o500
        or s.st_size != 9934136
    ):
        raise ValueError
    with BINARY.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != DIGEST:
            raise ValueError


def identity(grant):
    return hashlib.sha256(json.dumps(grant, sort_keys=True).encode()).hexdigest()


RANDOMX_THREADS = (2, 4, 6, 8, 10, 12)


def model_active():
    # Check only process names on the dedicated machine. Never kill other processes.
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if (proc / "comm").read_bytes().strip() in (b"llama-server", b"ollama", b"llama-cli"):
                return True
        except (FileNotFoundError, ProcessLookupError):
            continue
    return False


def capacity(grant, threads, profile="randomx"):
    logical = os.cpu_count() or 0
    if profile != "randomx":
        return threads * 2 <= logical
    path = ROOT / "dedicated.json"
    try:
        private(path)
    except FileNotFoundError:
        return threads in (2, 4, 6) and threads * 2 <= logical
    doc = json.loads(path.read_bytes(), object_pairs_hook=unique)
    return (
        doc == dict(identity=identity(grant), expires=grant["expires"], max_threads=12)
        and type(doc["expires"]) is int
        and type(doc["max_threads"]) is int
        and threads in RANDOMX_THREADS
        and (threads if threads > 6 else threads * 2) <= logical
        and not model_active()
    )


def telemetry():
    path = ROOT / "compute_metrics.py"
    s = path.lstat()
    if (
        not stat.S_ISREG(s.st_mode)
        or s.st_uid != os.getuid()
        or s.st_mode & 0o7022
        or s.st_nlink != 1
    ):
        raise ValueError
    return runpy.run_path(str(path))["snapshot"]()


def ai_telemetry(body):
    """Only the authorized AI role can read a sample during a reservation.

    This never calls the role switch, starts a service or releases a permit.
    Keep ordinary Compute operations, including plain telemetry, interlocked.
    """
    if set(body) != {"type", "token"} or not isinstance(body["token"], str):
        raise ValueError
    private(ROOT, True)
    private(RUN, True)
    helper = ROOT / "role_switch.py"
    private(helper, limit=65536)
    role = runpy.run_path(str(helper))
    agent = ROOT.parent / "jarvis-agent"
    unit = ROOT.parents[2] / ".config/systemd/user" / role["UNIT"]
    worker = SimpleNamespace(**globals())

    def check():
        try:
            grant = role["_grant"](worker, body, agent, unit)
        except role["Refused"] as exc:
            raise ValueError from exc
        try:
            marker = read(role["MARKER"])
        except FileNotFoundError as exc:
            raise ValueError("AI role not reserved") from exc
        if (
            marker != {key: grant[key] for key in ("binding", "agent_expires", "unit_sha256")}
            or type(marker["agent_expires"]) is not int
        ):
            raise ValueError
        return grant

    before = check()
    result = telemetry()
    if check() != before:
        raise ValueError
    return {"telemetry": result}


def gpu_helper():
    path = ROOT / "gpu_copy.py"
    private(path, limit=65536)
    return path


def control(body):
    grant = permit()
    if body == {"type": "telemetry"}:
        data = telemetry()
        if permit() != grant:
            raise ValueError
        return {"telemetry": data}
    if (
        type(body) is not dict
        or set(body) != {"type", "action", "token", "trial", "threads", "issued", "profile"}
        or body["type"] != "offline_trial"
        or body["profile"] not in grant["profiles"]
        or type(body["token"]) is not str
        or not body["token"].isascii()
        or type(body["trial"]) is not str
        or not hmac.compare_digest(grant["token"], body["token"])
        or not ID.fullmatch(body["trial"])
        or body["action"] not in ("start", "poll", "cancel")
        or type(body["issued"]) is not int
        or type(body["threads"]) is not int
        or body["threads"]
        not in {
            "gpu-copy": (1,),
            "compression": (2, 4, 6),
            "randomx": RANDOMX_THREADS,
        }[body["profile"]]
    ):
        raise ValueError
    trial, threads, profile = body["trial"], body["threads"], body["profile"]
    cap = MAX_SECONDS[profile]
    with guard():
        if grant != permit():
            raise ValueError
        now_s = now()
        try:
            state = read("trial.json")
        except FileNotFoundError:
            state = {}
        if body["action"] == "start":
            if (
                abs(time.time_ns() // 1000000 - body["issued"]) > 15000
                or trial == state.get("trial")
                or body["issued"] <= state.get("issued", 0)
                or grant["expires"] - time.time() < cap
                or not capacity(grant, threads, profile)
            ):
                raise ValueError
            if (
                state.get("state") in ACTIVE
                and 0 <= now_s - state["start"] < MAX_SECONDS[state["profile"]] + 5
            ):
                raise ValueError
            if profile == "randomx":
                check_binary()
            elif profile == "gpu-copy":
                gpu_helper()
            state = dict(
                state="starting",
                grant=identity(grant),
                trial=trial,
                profile=profile,
                threads=threads,
                issued=body["issued"],
                start=now_s,
                lease=now_s,
            )
            write("trial.json", state)
            try:
                subprocess.run(
                    _unit(trial, threads, profile),
                    check=True,
                    timeout=3,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except (OSError, subprocess.SubprocessError):
                state.update(state="failed", reason="unit")
                write("trial.json", state)
        elif state.get("grant") != identity(grant):
            raise ValueError
        elif any(state.get(k) != body[k] for k in ("trial", "issued", "threads", "profile")):
            raise ValueError
        elif state["state"] in ACTIVE:
            if not 0 <= now_s - state["start"] < cap + 4:
                state.update(state="failed", reason="timeout")
            elif body["action"] == "cancel" or not 0 <= now_s - state["lease"] < LEASE:
                state["state"] = "stopping"
            elif state["state"] != "stopping":
                state["lease"] = now_s
            write("trial.json", state)
        return {"trial": trial, "state": state["state"], "result": state.get("result")}


def isolated():
    for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
        try:
            with socket.socket(family):
                raise ValueError("network isolation required")
        except PermissionError:
            pass


def temperature():
    values = []
    for chip in Path("/sys/class/hwmon").glob("hwmon*/name"):
        if chip.read_text().strip() not in ("k10temp", "coretemp"):
            continue
        for sensor in chip.parent.glob("temp*_input"):
            values.append(int(sensor.read_text()) / 1000)
    if not values or not 0 < max(values) < 75:
        raise ValueError("CPU sensor missing or outside profile")
    return max(values)


class Interrupted(Exception):
    pass


def available(trial):
    try:
        grant = permit()
    except (OSError, ValueError):
        raise Interrupted("permit") from None
    state = read("trial.json")
    current = now()
    if (
        state["trial"] != trial
        or state["grant"] != identity(grant)
        or state["profile"] not in grant["profiles"]
        or not capacity(grant, state["threads"], state["profile"])
        or state["state"] not in ("starting", "running")
        or not 0 <= current - state["lease"] < LEASE
        or not 0 <= current - state["start"] < MAX_SECONDS[state["profile"]] - 3
    ):
        raise Interrupted("lease")
    return state


def cpu_times():
    with open("/proc/stat") as f:
        row = [int(i) for i in f.readline().split()[1:9]]
    if len(row) != 8:
        raise ValueError
    return sum(row), row[3] + row[4]


def headroom():
    with open("/proc/meminfo") as f:
        remaining = next(int(line.split()[1]) for line in f if line.startswith("MemAvailable:"))
    return remaining >= 3 * 2**20


def watch(state, started, peak, check=None, batch=None):
    threads = state["threads"]
    observed, (ticks, idle) = started, cpu_times()
    deadline = started + DURATION[state["profile"]]
    while now() < deadline:
        if check:
            check()
        available(state["trial"])
        peak = max(peak, temperature())
        if now() - observed >= 2:
            new_ticks, new_idle = cpu_times()
            threshold = (threads + 1.5) / (os.cpu_count() or 1)
            if (
                not headroom()
                or new_ticks <= ticks
                or not 0 <= new_idle - idle <= new_ticks - ticks
                or 1 - (new_idle - idle) / (new_ticks - ticks) > threshold
            ):
                raise Interrupted("load")
            observed, ticks, idle = now(), new_ticks, new_idle
        if batch:
            batch(min(deadline, now() + 0.2))
        else:
            time.sleep(max(0, min(0.2, deadline - now())))
    return max(peak, temperature())


def compress_buffer(data, stop, deadline):
    count = 0
    while not stop.is_set() and now() < deadline:
        zlib.compress(data, level=6)
        count += len(data)
    return count


def compression(state, peak):
    # One immutable synthetic MiB shared by all threads. No user files are read.
    data = bytes(range(256)) * 4096
    stop = threading.Event()
    threads = state["threads"]
    with ThreadPoolExecutor(max_workers=threads) as pool:
        started = now()
        deadline = started + DURATION["compression"]
        try:
            work = [pool.submit(compress_buffer, data, stop, deadline) for _ in range(threads)]
            peak = watch(state, started, peak)
        finally:
            stop.set()
    elapsed = now() - started
    total = sum(task.result() for task in work)
    if total <= 0 or elapsed <= 0:
        raise ValueError
    return dict(
        threads=threads,
        peak_cpu_c=peak,
        mib_per_second=round(total / (2**20 * elapsed), 2),
        elapsed_s=round(elapsed, 2),
    )


class SampleError(Exception):
    """Only fixed reason codes are retained in the private run directory."""


def randomx(state, peak, resource):
    threads = state["threads"]
    args = [
        str(BINARY),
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
    started = now()
    output = bytearray()
    with tempfile.TemporaryDirectory(dir=RUN) as scratch:
        with subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            cwd=scratch,
            env=dict(HOME=scratch, PATH="/usr/bin:/bin", LANG="C"),
            pass_fds=(resource.fileno(),),
        ) as proc:

            def drain():
                while chunk := proc.stdout.read(MAX_OUTPUT + 1 - len(output)):
                    output.extend(chunk)
                    if len(output) > MAX_OUTPUT:
                        raise SampleError("output")

            def check():
                drain()
                if proc.poll() is not None:
                    raise SampleError("early-exit")

            try:
                os.set_blocking(proc.stdout.fileno(), False)
                peak = watch(state, started, peak, check)
                check()
            finally:
                if proc.poll() is None:
                    proc.send_signal(signal.SIGINT)
                    try:
                        proc.wait(4)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
            drain()

    if proc.returncode not in (0, -signal.SIGINT, 128 + signal.SIGINT):
        raise SampleError("exit")
    text = output.decode("ascii", "replace")
    if "benchmark hashes 1M algo rx/0" not in text or "stratum" in text.lower():
        raise SampleError("unexpected-benchmark")
    rates = [float(v) for v in re.findall(r"speed\s+10s/60s/15m\s+([0-9]+(?:\.[0-9]+)?)\s", text)]
    if len(rates) < 3 or not 0 < min(rates) <= max(rates) < 1e8:
        raise SampleError("rates")
    return dict(
        threads=threads,
        hashes_per_second=round(statistics.mean(rates), 1),
        elapsed_s=round(now() - started, 2),
        peak_cpu_c=peak,
    )


def sample(trial, resource):
    isolated()
    with guard():
        state = available(trial)
        if state["state"] != "starting":
            raise Interrupted("state")
        if state["profile"] == "randomx":
            check_binary()
        peak = temperature()
        if peak >= 60 or os.getloadavg()[0] > 2 or not headroom():
            raise Interrupted("busy")
        state["state"] = "running"
        write("trial.json", state)
    if state["profile"] == "compression":
        return compression(state, peak)
    if state["profile"] == "gpu-copy":

        def monitor(started, batch):
            watch(state, started, peak, batch=batch)

        helper = runpy.run_path(str(gpu_helper()))
        try:
            return helper["sample"](now, monitor)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise SampleError("gpu") from None
    return randomx(state, peak, resource)


def supervise(trial):
    result = reason = None
    with (RUN / "trial.resource").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        try:
            result = sample(trial, lock)
            status = "completed"
        except Interrupted as exc:
            status, reason = "interrupted", str(exc)
        except SampleError as exc:
            status, reason = "failed", str(exc)
        except Exception:
            status, reason = "failed", "runtime"
        with guard():
            state = read("trial.json")
            if state["trial"] != trial or state["state"] not in ACTIVE:
                return
            try:
                available(trial)
            except Interrupted as exc:
                status, result, reason = "interrupted", None, str(exc)
            state.update(state=status, result=result)
            if reason:
                state["reason"] = reason
            write("trial.json", state)


def request(stream):
    line = stream.readline(MAX_REQUEST + 1)
    if not 0 < len(line) <= MAX_REQUEST:
        raise ValueError
    body = json.loads(line.decode("utf-8"), object_pairs_hook=unique)
    if type(body) is dict and body.get("type") == "ai_telemetry":
        return ai_telemetry(body)
    if type(body) is dict and body.get("type") == "role_switch":
        try:
            private(ROOT, True)
            private(RUN, True)
            helper = ROOT / "role_switch.py"
            private(helper, limit=65536)
            return runpy.run_path(str(helper))["switch"](SimpleNamespace(**globals()), body)
        except Exception:
            return {"role_error": "permission"}
    if type(body) is dict and body.get("type") == "pool_session":
        helper = ROOT / "pool_session.py"
        private(helper, limit=65536)
        private(ROOT / "pool-permit.json")
        permit()
        signal.alarm(0)
        result = runpy.run_path(str(helper))["bridge"](body)
        if result not in (None, 0):
            raise ValueError
        return None
    return control(body)


def main():
    os.umask(0o077)
    try:
        if os.environ.get("SSH_ORIGINAL_COMMAND"):
            raise ValueError
        if len(sys.argv) == 2 and ID.fullmatch(sys.argv[1]):
            supervise(sys.argv[1])
            return 0
        if len(sys.argv) != 1:
            raise ValueError
        signal.alarm(8)
        reply = request(sys.stdin.buffer)
        if reply is not None:
            print(json.dumps(reply, allow_nan=False), flush=True)
        return 0
    except Exception:
        print('{"error":"request denied"}', flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
