"""One explicitly requested laptop job, independent of remote pool and test sessions."""

import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import selectors
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import compute_dual, compute_gpu, compute_nodes, compute_pool, compute_records
from . import compute_spare_guard as guard
from .compute_pool_stream import MESSAGES, now

BINARIES = {
    "xmrig": (9934136, "d4eeeea12d4c0f2e9e5c1e5421c7993f2627af00521465c9ad942457e519888c"),
    "wildrig-ng": (46896328, "c5028b7fb1159c06d8e795c87d0b0cfe56f3f5cac9d031473627668f192ae104"),
}
SAMPLES = "spare-samples.json"
LIMIT = 115
THERMAL = "The laptop reached its temperature limit. Let it cool before testing again."
SAFETY = {
    **MESSAGES,
    **compute_dual.REASONS,
    "temperature": THERMAL,
    "load": "The laptop is busy or memory is low.",
    "binary": "Check the installed laptop program.",
    "runtime": "The laptop program could not continue.",
    "connection": "The laptop lost the pool connection.",
    "sensor": "Check the laptop sensors and AC power.",
    "unsupported": "This test requires the supported laptop hardware.",
    "permit": "Laptop checks failed. Check AC power, hardware and permissions.",
}


def valid_option(option):
    return type(option) is int and option in (1, 2) or option == "gpu"


def valid_sample(row):
    return (
        type(row) is dict
        and set(row) == {"threads", "hashes_per_second", "at", "peak_cpu_c"}
        and valid_option(row["threads"])
        and type(row["hashes_per_second"]) in (int, float)
        and 0 < row["hashes_per_second"] < (2e8 if row["threads"] == "gpu" else 1e6)
        and type(row["at"]) is int
        and 0 < row["at"] <= time.time() + 60
        and type(row["peak_cpu_c"]) in (int, float)
        and 0 < row["peak_cpu_c"] < 75
    )


def binary_info(path, name, *, verify=False):
    size, digest = BINARIES[name]
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o500
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
        or info.st_size != size
    ):
        raise ValueError("Invalid laptop executable.")
    if verify:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as raw:
            if hashlib.file_digest(raw, "sha256").hexdigest() != digest:
                raise ValueError("Unexpected laptop executable.")
    return info.st_dev, info.st_ino, info.st_ctime_ns


def select_cpus(option):
    if not valid_option(option):
        raise ValueError("Choose an available laptop test.")
    cores = guard.efficiency_cpus()
    if len(cores) < 2:
        raise ValueError("Cannot verify the laptop efficiency cores.")
    # Spread two workers across the efficiency clusters on Alder Lake.
    return (
        ()
        if option == "gpu"
        else (cores[len(cores) // 2],)
        if option == 1
        else (cores[0], cores[len(cores) // 2])
    )


def decode(line, old, gpu):
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError
        return data

    row = json.loads(line, object_pairs_hook=unique)
    if type(row) is not dict or set(row) != {
        "state",
        "reason",
        "accepted",
        "rejected",
        "hashes_per_second",
        "temp_c",
    }:
        raise ValueError
    rate, temp = row["hashes_per_second"], row["temp_c"]
    if (
        row["state"] not in ("starting", "running", "completed", "failed")
        or type(row["reason"]) is not str
        or row["reason"]
        and row["reason"] not in SAFETY
        or (row["state"] == "failed") != bool(row["reason"])
        or any(
            type(row[k]) is not int or not old[k] <= row[k] <= 10**9
            for k in ("accepted", "rejected")
        )
        or (
            rate is not None
            and (type(rate) not in (int, float) or not 0 < rate < (2e8 if gpu else 1e6))
        )
        or row["state"] == "completed"
        and rate is None
        or (temp is None and row["state"] != "failed")
        or (temp is not None and (type(temp) not in (int, float) or not 0 < temp < 150))
    ):
        raise ValueError
    return row


def unit(stage, name, cpus, paid):
    gpu = not cpus
    flags = [
        "NoNewPrivileges=yes",
        "PrivateTmp=yes",
        "ProtectSystem=strict",
        "ProtectHome=tmpfs",
        "BindReadOnlyPaths=" + str(stage),
        "InaccessiblePaths=-/run/user/%U",
        "SystemCallArchitectures=native",
        "SystemCallErrorNumber=EPERM",
        "Restart=no",
        "KillMode=control-group",
        "LimitCORE=0",
        "UMask=0077",
        "Nice=19",
        "MemorySwapMax=0",
        "TasksMax=72",
        "CPUQuota=100%",
        "CPUQuotaPeriodSec=20ms",
        "MemoryMax=2048M" if gpu else "MemoryMax=3550M",
        "RuntimeMaxSec=900" if paid else f"RuntimeMaxSec={LIMIT}",
        "TimeoutStopSec=2",
    ]
    deny = "io_uring_setup io_uring_enter io_uring_register @mount @reboot @swap @module @raw-io @debug"
    if not gpu:
        flags.append("CPUAffinity=" + " ".join(map(str, cpus)))
        deny += " sched_setaffinity"
    if paid:
        flags.append("RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX")
    else:
        flags.extend(["PrivateNetwork=yes", "RestrictAddressFamilies=AF_UNIX"])
        deny += " connect accept accept4" if gpu else " @network-io"
    flags.append("SystemCallFilter=~" + deny)
    helper = "spare_gpu.py" if gpu else "spare_cpu.py"
    return [
        "/usr/bin/systemd-run",
        "--user",
        "--quiet",
        "--collect",
        "--wait",
        "--pipe",
        "--unit=" + name,
        *(a for flag in flags for a in ("-p", flag)),
        "/usr/bin/python3",
        "-I",
        str(stage / helper),
    ]


def helper_directory() -> Path:
    """Find helpers from this checkout or this exact wheel's install record."""
    package = Path(__file__).resolve().parent
    if package.parent.name == "src":
        return package.parent.parent / "deploy/compute"

    # Use the distribution record so user, venv and --target installations
    # resolve the files that actually shipped with this copy of the package.
    from importlib.metadata import PackageNotFoundError, distribution

    try:
        dist = distribution("jarvis-local")
    except PackageNotFoundError:
        raise ValueError("Missing installation record. Reinstall JARVIS.") from None
    if Path(dist.locate_file("jarvis")).resolve() == package:
        for entry in dist.files or ():
            if entry.parts[-4:] == ("share", "jarvis-local", "compute", "spare_cpu.py"):
                return Path(entry.locate()).parent.resolve()
    raise ValueError("Missing Compute helpers. Reinstall JARVIS.")


def stage_files(directory, path, gpu):
    # Only verified sources and one executable are visible under the private home mount.
    names = (
        ["spare_gpu.py", "gpu_session.py", "gpu_benchmark.py"]
        if gpu
        else ["spare_cpu.py", "pool_session.py"]
    )
    helpers = helper_directory()
    for name in [*names, "guard.py"]:
        src = Path(guard.__file__) if name == "guard.py" else helpers / name
        info = src.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_mode & 0o7002
            or info.st_uid != os.getuid()
            or info.st_size > 65536
        ):
            raise ValueError
        (directory / name).write_bytes(src.read_bytes())
    if gpu:
        (directory / "dual").mkdir(mode=0o700)
    target = directory / ("dual/wildrig-ng" if gpu else "xmrig")
    size, digest = BINARIES[target.name]
    h = hashlib.sha256()
    with (
        os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as inp,
        target.open("xb") as out,
    ):
        while size > 0:
            chunk = inp.read(min(size, 1 << 20))
            if not chunk:
                raise ValueError
            size -= len(chunk)
            out.write(chunk)
            h.update(chunk)
        if inp.read(1) or h.hexdigest() != digest:
            raise ValueError
        os.fchmod(out.fileno(), 0o500)


@contextlib.contextmanager
def launch(root, path, cpus, address):
    name = "jarvis-spare-" + secrets.token_hex(16)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        folder = Path(tmp)
        if not re.fullmatch(r"/[a-zA-Z0-9._/-]+", tmp):
            raise ValueError
        stage_files(folder, path, not cpus)
        with subprocess.Popen(
            unit(folder, name, cpus, bool(address)),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        ) as proc:
            try:
                payload = (
                    json.dumps(
                        dict(kind="pool" if address else "test", cpus=cpus, address=address)
                    ).encode()
                    + b"\n"
                )
                if proc.stdin.write(payload) != len(payload):
                    raise ValueError
                yield proc
            finally:
                # EOF stops the child even on abrupt hub exit. Kill only our own
                # randomly named transient unit if it does not acknowledge EOF.
                proc.stdin.close()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    try:
                        subprocess.run(
                            ["/usr/bin/systemctl", "--user", "stop", name],
                            check=True,
                            timeout=4,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                    finally:
                        if proc.poll() is None:
                            proc.kill()


def blank():
    return dict(
        state="idle",
        kind=None,
        detail="",
        threads=None,
        seconds_left=None,
        hashes_per_second=None,
        accepted=0,
        rejected=0,
        peak_cpu_c=None,
        gpu_temp_c=None,
    )


class Spare:
    """No paid job survives host exit, disconnect, expiration or a global stop."""

    def __init__(self, app, root):
        self.app, self.root = app, root
        self.lock = threading.RLock()
        self.view = blank()
        self.cancel = self.pending = self.timer = self.deadline = self.thread = None
        self.closed = False

    def _binding(self, option):
        folder = self.root / "spare"
        compute_nodes.private(self.root, True)
        compute_nodes.private(folder, True)
        path = folder / ("wildrig-ng" if option == "gpu" else "xmrig")
        return path, binary_info(path, path.name), select_cpus(option)

    def _installed(self, option):
        try:
            self._binding(option)
            return True
        except (ValueError, OSError):
            return False

    def _samples(self):
        return [
            r
            for r in compute_records.read(self.root, SAMPLES, 3, valid_sample)
            if r["at"] > time.time() - 86400
        ]

    def _sample(self, option):
        for row in self._samples():
            if row["threads"] == option:
                return row
        raise ValueError("Complete a fresh offline test on this laptop first.")

    def snapshot(self, cards=None):
        with self.lock:
            view = dict(self.view)
            enabled = self._installed(1)
            gpu = enabled and self._installed("gpu")
            busy = self.cancel is not None
            reason = guard.check(self.app, initial=True) if enabled and not busy else ""
            if self.deadline:
                view["seconds_left"] = max(0, round(self.deadline - now()))
            if reason and not busy:
                view["detail"] = reason
            available = enabled and not self.closed and not busy and not reason
            # Never wake the NVIDIA device to draw the card. Reuse available
            # readings and let the isolated worker enforce live startup limits.
            hint = ""
            if gpu and cards is not None and not busy:
                card = compute_gpu.single_nvidia(cards)
                if card.get("name") != "NVIDIA GeForce RTX 4050 Laptop GPU":
                    hint = "This profile requires one RTX 4050 Laptop GPU."
                elif (card.get("gpu_c") or 0) >= 48:
                    hint = "Wait for the GPU to cool below 48 °C."
                elif (card.get("gpu_pct") or 0) >= 20 or (
                    card.get("vram_free_mib") is not None and card["vram_free_mib"] < 4608
                ):
                    hint = "Wait for the GPU to become idle with at least 4.5 GiB free."
            view.update(
                enabled=enabled,
                available=available,
                samples=self._samples() if enabled else [],
                gpu_enabled=gpu,
                gpu_ready=gpu and available and not hint,
                gpu_detail=hint or "GPU temperature, memory and usage are checked at startup.",
            )
            return view

    def busy(self):
        with self.lock:
            return self.cancel is not None

    def expire(self, ticket=None):
        with self.lock:
            if not ticket or self.pending and self.pending["ticket"] == ticket:
                self.pending = None
                if self.timer:
                    self.timer.cancel()
                    self.timer = None

    def stop(self):
        with self.lock:
            self.expire()
            if self.cancel is not None:
                self.cancel.set()
                self.view.update(state="stopping", detail="Stopping laptop work.")

    def close(self):
        with self.lock:
            self.closed = True
            self.stop()
            thread = self.thread
        if thread:
            thread.join(8)

    def _ready(self, option):
        if self.closed or self.cancel is not None or os.path.lexists(self.root / "compute-stop"):
            raise ValueError("Laptop work is busy or stopped.")
        if not valid_option(option) or not self._installed(1) or not self._installed(option):
            raise ValueError("Choose a configured laptop test.")
        reason = guard.check(self.app, initial=True)
        if reason:
            raise ValueError(reason)
        return self._binding(option)

    def review(self, threads, address):
        compute_pool.validate_address("POL", address)
        with self.lock:
            binding = self._ready(threads)
            sample = self._sample(threads)
            self.expire()
            ticket = secrets.token_hex(32)
            expires = int(time.time()) + compute_pool.TTL
            self.pending = dict(
                ticket=ticket,
                address=address,
                threads=threads,
                binding=binding,
                sample=sample,
                expires=expires,
                deadline=now() + compute_pool.TTL,
            )
            self.timer = threading.Timer(compute_pool.TTL, self.expire, args=(ticket,))
            self.timer.daemon = True
            self.timer.start()
            return dict(ticket=ticket, expires=expires)

    def start(self, ticket, confirmed):
        with self.lock:
            plan = self.pending
            if (
                not plan
                or confirmed is not True
                or type(ticket) is not str
                or not ticket.isascii()
                or not hmac.compare_digest(plan["ticket"], ticket)
            ):
                raise ValueError("Review and confirm this laptop session first.")
            self.expire()
            option = plan["threads"]
            if (
                plan["expires"] <= time.time()
                or plan["deadline"] <= now()
                or self._ready(option) != plan["binding"]
                or self._sample(option) != plan["sample"]
            ):
                raise ValueError("Laptop conditions changed. Review again.")
            self._begin(option, plan["binding"], plan["address"])
            return self.snapshot()

    def test(self, threads):
        with self.lock:
            binding = self._ready(threads)
            self.expire()
            self._begin(threads, binding, "")

    def _begin(self, option, binding, address):
        self.view = blank()
        self.view.update(
            state="checking",
            kind="pool" if address else "test",
            threads=option,
            detail="Checking the laptop and session limits.",
        )
        self.cancel = threading.Event()
        self.thread = threading.Thread(
            target=self._run,
            args=(self.cancel, option, binding, address),
            name="jarvis-spare",
            daemon=True,
        )
        try:
            self.thread.start()
        except RuntimeError:
            self.thread = self.cancel = None
            self.view = blank()
            raise ValueError("Could not start laptop supervision.") from None

    def _safe(self, cancel, option, binding, *, initial=False):
        if cancel.is_set() or os.path.lexists(self.root / "compute-stop"):
            return "Laptop work stopped."
        if self._binding(option) != binding:
            return "Laptop hardware or permission changed."
        return guard.check(self.app, initial=initial)

    def _observe(self, proc, cancel, option, binding, paid):
        gpu = option == "gpu"
        last = now()
        buffer = b""
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while True:
                reason = self._safe(cancel, option, binding)
                if reason:
                    return "stopped", reason
                t = now()
                if t - last >= 15 or t > self.deadline:
                    return "failed", "Laptop work exceeded its time or reporting limit."
                cpu = guard._temperature() / 1000
                if cpu >= 75:
                    return "stopped", THERMAL
                with self.lock:
                    self.view["peak_cpu_c"] = max(cpu, self.view["peak_cpu_c"] or 0)
                if not selector.select(0.75):
                    continue
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    return "failed", "The laptop worker exited without confirmation."
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    if len(line) > 512:
                        raise ValueError
                    row = decode(line, self.view, gpu)
                    if not paid and (row["accepted"] or row["rejected"]):
                        raise ValueError
                    last = now()
                    with self.lock:
                        if cancel.is_set():
                            return "stopped", "Laptop work stopped."
                        if gpu:
                            self.view["gpu_temp_c"] = row["temp_c"]
                        elif row["temp_c"]:
                            self.view["peak_cpu_c"] = max(row["temp_c"], self.view["peak_cpu_c"])
                        for key in ("accepted", "rejected", "hashes_per_second"):
                            self.view[key] = row[key]
                        if row["state"] == "failed":
                            return "failed", (
                                SAFETY[row["reason"]]
                                if gpu
                                else MESSAGES.get(row["reason"], SAFETY[row["reason"]])
                            )
                        if row["temp_c"] is not None and row["temp_c"] >= 75:
                            return "stopped", THERMAL
                        if row["state"] == "completed":
                            if buffer or proc.wait(timeout=2) != 0:
                                raise ValueError
                            return "completed", (
                                "Check unMineable for credit."
                                if paid
                                else "Offline test complete. No earnings."
                            )
                        self.view.update(
                            state=row["state"] if paid else "testing",
                            detail="POL session on this laptop."
                            if paid
                            else "Testing with network access blocked.",
                        )
                if len(buffer) > 512:
                    raise ValueError

    def _run(self, cancel, option, binding, address):
        state, detail = "failed", "The isolated laptop worker could not complete its checks."
        try:
            if address:
                if cancel.is_set() or not compute_pool.terms("POL"):
                    detail = "Unable to confirm Polygon PoS and the 3 POL minimum."
                    return
            reason = self._safe(cancel, option, binding, initial=True)
            if reason:
                state, detail = "stopped", reason
                return
            path, _, cpus = binding
            with self.lock:
                self.deadline = now() + (900 if address else LIMIT)
            with launch(self.root, path, cpus, address) as proc:
                state, detail = self._observe(proc, cancel, option, binding, bool(address))
            if state == "completed" and not address and not cancel.is_set():
                reason = self._safe(cancel, option, binding)
                if reason:
                    state, detail = "stopped", reason
                    return
                sample = dict(
                    threads=option,
                    at=int(time.time()),
                    hashes_per_second=self.view["hashes_per_second"],
                    peak_cpu_c=self.view["peak_cpu_c"],
                )
                if not valid_sample(sample):
                    raise ValueError
                rows = [sample] + [r for r in self._samples() if r["threads"] != option]
                compute_records.write(self.root, SAMPLES, rows)
        except Exception:
            state, detail = (
                "failed",
                "Laptop worker could not complete. Check isolation, power and hardware.",
            )
        finally:
            with self.lock:
                if cancel.is_set():
                    state, detail = "stopped", "Laptop work stopped."
                self.view.update(state=state, detail=detail, seconds_left=None)
                self.cancel = self.thread = self.deadline = None
