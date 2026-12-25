#!/usr/bin/env python3
"""Operator-only, offline GPU test. A sample is never a request to mine or unload a model."""

import argparse
import hashlib
import json
import os
import runpy
import select
import shlex
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from jarvis import compute_gpu, compute_metrics  # noqa:E402
from jarvis import compute_nodes as nodes  # noqa:E402

DEPLOY = PROJECT / "deploy/compute"
STAGE = DEPLOY / "gpu_stage.py"
STAGING = runpy.run_path(str(STAGE))
FILES = STAGING["FILES"]
ERRORS = STAGING["ERRORS"]
ARCHIVE = (114231976, "82913658363892dbc0f2638b070476234476e06e084fed60db861cb7e161a6af")
PREFIX = "cuda_nvrtc-linux-x86_64-12.9.86-archive/lib/"
WILDRIG_ARCHIVE = (29866583, "10601f5be684089ff783fb0464b945af7df99c1451710e101878c4dd201a91f5")
WILDRIG = STAGING["WILDRIG"]


def checked(file, expected):
    st = os.fstat(file.fileno())
    if (
        not stat.S_ISREG(st.st_mode)
        or st.st_size != expected[0]
        or hashlib.file_digest(file, "sha256").hexdigest() != expected[1]
    ):
        raise ValueError("Unexpected release size or digest. Nothing was sent.")
    file.seek(0)


def prepare(binary, archive, target):
    """Extract only the two verified regular files. No archives cross the LAN."""
    with binary.open("rb") as src:
        checked(src, FILES["quantus-miner"])
        with (target / "quantus-miner").open("xb") as dst:
            for chunk in iter(lambda: src.read(1 << 20), b""):
                dst.write(chunk)
    with archive.open("rb") as file:
        checked(file, ARCHIVE)
        with tarfile.open(fileobj=file, mode="r|xz") as arc:
            for member in arc:
                name = member.name.removeprefix(PREFIX)
                if member.name != PREFIX + name or name not in FILES or name == "quantus-miner":
                    continue
                if not member.isfile() or member.size != FILES[name][0]:
                    raise ValueError("Invalid runtime component.")
                with arc.extractfile(member) as src, (target / name).open("xb") as dst:
                    for chunk in iter(lambda: src.read(1 << 20), b""):
                        dst.write(chunk)
    for name, expected in FILES.items():
        with (target / name).open("rb") as file:
            checked(file, expected)


def prepare_wildrig(archive, target):
    """Select only the pinned 1.0.14 Linux executable, ignoring scripts and configuration."""
    output = target / "wildrig-ng"
    found = False
    with archive.open("rb") as file:
        checked(file, WILDRIG_ARCHIVE)
        with tarfile.open(fileobj=file, mode="r|gz") as arc:
            for member in arc:
                if member.name != "wildrig-ng/wildrig-ng":
                    continue
                if (
                    found
                    or member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE)
                    or member.issparse()
                    or member.size != WILDRIG[0]
                ):
                    raise ValueError("Invalid WildRig release component.")
                with arc.extractfile(member) as src, output.open("xb") as dst:
                    for chunk in iter(lambda: src.read(1 << 20), b""):
                        dst.write(chunk)
                found = True
    if not found:
        raise ValueError("WildRig executable missing from release.")
    with output.open("rb") as file:
        checked(file, WILDRIG)
    output.chmod(0o500)


def probe(registry, name, *, wildrig=False):
    item, stamp = registry._read(name, with_stamp=True)
    grant = nodes.grant(registry.root, item, stamp)
    if (
        "gpu-copy" not in item["profiles"]
        or grant["expires"] < time.time() + 150
        or os.path.lexists(registry.root / "compute-stop")
    ):
        raise ValueError("Requires a current, enabled offline GPU worker and Allow Compute.")
    response, _, _ = nodes.exchange(
        registry.root, item, {"type": "telemetry"}, threading.Event(), 6
    )
    if type(response) is not dict or set(response) != {"telemetry"}:
        raise ValueError("Missing GPU telemetry.")
    sample = compute_metrics.normalize(response["telemetry"])
    row = compute_gpu.readiness(dict(item, state="online", busy=False, telemetry=sample), "Quantus")
    if row["state"] != "available":
        raise ValueError(row["detail"])
    if wildrig:
        cards = sample.get("gpus", [])
        card = cards[0] if len(cards) == 1 else {}
        if not 0 < (card.get("gpu_c") or 0) < 48 or (card.get("vram_free_mib") or 0) < 640:
            raise ValueError("WildRig needs a GPU below 48°C with at least 640 MiB free VRAM.")
    if not (
        0 < (sample["cpu_c"] or 0) < 60
        and sample["cpu_pct"] is not None
        and sample["cpu_pct"] < 25
        and (sample["ram_available_mib"] or 0) >= 6144
    ):
        raise ValueError("Wait for a cool, idle worker with at least 6 GiB available RAM.")
    return item, stamp, grant, row


def chunks(token, stage, *, wildrig=False):
    code = (DEPLOY / "gpu_benchmark.py").read_bytes()
    if not 0 < len(code) <= 65536:
        raise ValueError("Unexpected benchmark script size.")
    compile(code, "gpu_benchmark.py", "exec")
    header = dict(token=token, length=len(code), digest=hashlib.sha256(code).hexdigest())
    if wildrig:
        header["runtime"] = "wildrig-ng"
    yield json.dumps(header).encode() + b"\n"
    yield code
    for name in ("wildrig-ng",) if wildrig else FILES:
        with (stage / name).open("rb") as stream:
            yield from iter(lambda: stream.read(1 << 20), b"")


def transmit(home, target, payload, allowed):
    # Restricted worker keys cannot install a program. This command is only
    # available to the local operator using an existing maintenance login.
    command = [
        *nodes.SSH,
        *nodes.ssh_target(home, target),
        "/usr/bin/python3 -I -c " + shlex.quote(STAGE.read_text()),
    ]
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
    ) as proc:
        try:
            limit = time.monotonic() + 100

            def pulse():
                if time.monotonic() >= limit or not allowed():
                    raise ValueError("Stopped because access changed or the check timed out.")

            os.set_blocking(proc.stdin.fileno(), False)
            for chunk in payload:
                pulse()
                data = memoryview(chunk)
                while data:
                    if time.monotonic() >= limit:
                        raise ValueError("Upload timed out.")
                    if not select.select([], [proc.stdin], [], 0.25)[1]:
                        pulse()
                        continue
                    try:
                        data = data[os.write(proc.stdin.fileno(), data) :]
                    except BlockingIOError:
                        continue
            limit = time.monotonic() + 44
            while proc.poll() is None:
                pulse()
                time.sleep(0.2)
            raw = proc.stdout.read(513)
            if proc.returncode or len(raw) > 512:
                raise ValueError("Worker did not confirm completion.")
            try:
                result = json.loads(raw)
            except (ValueError, RecursionError):
                raise ValueError("Invalid worker response.") from None
            if (
                type(result) is dict
                and type(result.get("error")) is str
                and result["error"] in ERRORS
            ):
                raise ValueError("GPU check stopped (" + result["error"] + ").")
            return result
        finally:
            proc.stdin.close()
            if proc.poll() is None:
                proc.kill()


def run(registry, name, binary=None, archive=None, *, wildrig=None):
    use_wildrig = wildrig is not None
    if (binary is None) != use_wildrig or (archive is None) != use_wildrig:
        raise ValueError("Choose either --wildrig or both --binary and --nvrtc.")
    item, stamp, grant, row = probe(registry, name, wildrig=use_wildrig)

    def current():
        return not os.path.lexists(registry.root / "compute-stop") and registry._current(
            item, stamp
        )

    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        if use_wildrig:
            prepare_wildrig(wildrig, stage)
        else:
            prepare(binary, archive, stage)
        if not current():
            raise ValueError("Worker permission changed.")
        payload = chunks(grant["token"], stage, wildrig=use_wildrig)
        result = transmit(registry.root.parent, item["target"], payload, current)
    if not current():
        raise ValueError("Worker permission changed.")
    if use_wildrig:
        compute_gpu.save(registry.root, item, stamp, row, result, wildrig=True)
    else:
        compute_gpu.save(registry.root, item, stamp, row, result)
    return result


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("name")
    runtime = parser.add_mutually_exclusive_group(required=True)
    runtime.add_argument("--binary", type=Path, help="Quantus executable, requires --nvrtc")
    runtime.add_argument("--wildrig", type=Path, help="WildRig Linux 1.0.14 .tar.gz archive")
    parser.add_argument("--nvrtc", type=Path, help="NVRTC archive for --binary only")
    args = parser.parse_args()
    if (args.binary is None) != (args.nvrtc is None):
        parser.error("Use --binary and --nvrtc together, or --wildrig alone.")
    home = Path(os.getenv("JARVIS_HOME", "~/.local/share/jarvis")).expanduser().resolve()
    try:
        result = run(
            nodes.Registry(SimpleNamespace(home=home)),
            args.name,
            args.binary,
            args.nvrtc,
            wildrig=args.wildrig,
        )
    except ValueError as error:
        parser.exit(1, str(error) + "\n")
    except (OSError, KeyError, TypeError, tarfile.TarError, subprocess.SubprocessError):
        parser.exit(
            1, "GPU sample unavailable. Check the input files, hardware and SSH connection.\n"
        )
    print(
        "Offline WildRig sample" if args.wildrig else "Offline Quantus sample",
        json.dumps(result, sort_keys=True),
    )


if __name__ == "__main__":
    main()
