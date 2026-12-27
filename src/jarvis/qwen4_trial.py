"""Bounded offline Qwen 4 trials from conversation structure or the live reviewed dataset."""

import argparse
import hashlib
import json
import math
import os
import re
import signal
import sqlite3
import statistics
import subprocess
import tempfile
import threading
from contextlib import closing, contextmanager
from heapq import nlargest
from pathlib import Path

from jarvis import qwen4, qwen4_dataset
from jarvis.config import Settings
from jarvis.instagram_people import InstagramPeople
from jarvis.personal_learning import PersonalLearning, fingerprint
from jarvis.runtime import gpu_snapshot, memory_snapshot
from jarvis.streaming import Cancelled
from jarvis.warm_runner import release_idle

LAB = Path.home() / ".local/share/jarvis-qwen4-trial"
WORKER = Path(__file__).resolve().with_name("qwen4_worker.py")
LABELS = ("direct", "ambiguous", "owner_only", "owner_missing")
SCOPE = [
    "/usr/bin/systemd-run",
    "--user",
    "--scope",
    "--quiet",
    "-p",
    "MemoryMax=25G",
    "-p",
    "MemorySwapMax=0",
    "-p",
    "CPUQuota=500%",
    "-p",
    "RuntimeMaxSec=15min",
    "-p",
    "TimeoutStopSec=15s",
    "--",
    "/usr/bin/setpriv",
    "--pdeathsig",
    "KILL",
    "--",
]

# The scope and setpriv exec in place. Fail closed if JARVIS died before
# setpriv armed its signal or if the launcher dropped the model lock.
_EXEC_GUARD = """
import os, sys
if os.getppid() != int(sys.argv[1]):
    raise SystemExit("Learning process exited before worker startup")
os.fstat(int(sys.argv[2]))
os.execv(sys.argv[3], sys.argv[3:])
"""


class Reader:
    """Training must never initialize, migrate, or update a personal library."""

    def __init__(self, path):
        self.path = path

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            yield db


def structure_rows(summaries):
    # Only numbers, a boolean and a four-way label leave the coverage scan.
    # Sample by unique structure so identical inputs cannot leak across the split.
    buckets = {label: {} for label in LABELS}
    counts = dict.fromkeys(LABELS, 0)
    for row in summaries:
        features = [row[key] for key in ("messages", "owner_labels", "peer_labels")]
        if any(type(value) is not int or value < 0 for value in features):
            raise ValueError("Invalid thread counts")
        n, own, peers = features
        label = row["category"]
        counts[label] += 1
        flag = "yes" if row["uncertain"] else "no"
        prompt = (
            f"Instagram: {n} messages, {own} owner labels, {peers} others, unclear labels {flag}. "
            "Reply direct, ambiguous, owner_only or owner_missing."
        )
        bucket = buckets[label]
        bucket[fingerprint(prompt)] = prompt
        if len(bucket) > 6:
            del bucket[max(bucket)]
    if min(map(len, buckets.values())) < 2:
        raise ValueError("Need at least two distinct conversations per routing category")
    rows = []
    for i in range(6):
        for label, bucket in buckets.items():
            if i < len(bucket):
                held = i < min(2, len(bucket) - 1)
                rows.append(
                    {"question": bucket[sorted(bucket)[i]], "answer": label, "holdout": held}
                )
    return rows, counts


def prepare(
    learner,
    model,
    mode,
    digest=None,
    *,
    original_ids=None,
    style_groups=None,
    for_training=False,
    owner_checks=False,
):
    checkpoint = qwen4.CHECKPOINTS[model]
    meta = {
        "mode": mode,
        "model": model,
        "source": checkpoint.source,
        "revision": checkpoint.revision,
        "quant": qwen4.QUANT,
    }
    if type(owner_checks) is not bool or (
        owner_checks and (mode != "reviewed" or original_ids is None)
    ):
        raise ValueError("Writing checks require an exact selection of reviewed replies")
    if owner_checks:
        meta["owner_checks"] = True
    if mode == "structure":
        with learner.db.connect() as db:
            db.execute("BEGIN")
            rows, meta["thread_counts"] = structure_rows(InstagramPeople._coverage_rows(db))
        meta["digest"] = fingerprint([meta, rows])
    elif mode == "reviewed":
        selected = (
            qwen4_dataset.preview(learner, model)
            if original_ids is None
            else qwen4_dataset.reviewed_snapshot(
                learner, model, original_ids, owner_only=owner_checks
            )
        )
        if digest != selected["digest"]:
            raise ValueError("Review the current Qwen 4 dataset and supply its exact digest")
        if not selected["train_count"] or not selected["evaluation_count"]:
            raise ValueError("Approve examples from at least two conversations or source groups")
        if for_training or original_ids is None or style_groups is not None:
            fit = qwen4_dataset.trial_fit(model, selected["pairs"], selected["holdout_groups"])
            if owner_checks and (not fit or fit["skipped"]):
                raise ValueError("Every reviewed reply in this plan must fit the checkpoint")
            if fit and (not fit["train_count"] or not fit["evaluation_count"]):
                raise ValueError(
                    f"Both splits need examples within {fit['limit']} tokens. "
                    "Review shorter examples before starting a Qwen 4 trial."
                )
            # Reconstruct existing trials without applying a new policy retroactively.
            if for_training:
                qwen4_dataset.require_clean_split(selected, fit)
        holdout = set(selected["holdout_groups"])
        if style_groups is not None:
            # Keep only anonymous, per-run group numbers in the metrics. Leave
            # the provenance format unchanged for previously reviewed trials.
            groups = {}
            for pair in selected["pairs"]:
                group = pair["group"]
                style_groups.append(
                    groups.setdefault(group, len(groups) + 1)
                    if group in holdout and pair["id"].startswith("style:")
                    else 0
                )
        rows = [
            {"question": p["question"], "answer": p["answer"], "holdout": p["group"] in holdout}
            for p in selected["pairs"]
        ]
        meta.update(digest=digest, example_ids=[p["id"] for p in selected["pairs"]])
    else:
        raise ValueError("Unknown trial mode")
    meta["holdout_indices"] = [i for i, row in enumerate(rows) if row["holdout"]]
    return rows, meta


def check_resources():
    if (memory_snapshot().get("available_gib") or 0) < 24:
        raise ValueError("Qwen 4 training needs 24 GiB of available RAM")
    devices = gpu_snapshot()["devices"]
    if (
        not devices
        or devices[0]["used_vram_bytes"] is None
        or (devices[0]["total_vram_bytes"] - devices[0]["used_vram_bytes"] < 5600 * 2**20)
    ):
        raise ValueError("Unload other models first. Training requires 5,600 MiB free on GPU 0")


def installed(model):
    return (
        isinstance(model, str)
        and model in qwen4.CHECKPOINTS
        and not LAB.is_symlink()
        and LAB.is_dir()
        and not LAB.stat().st_mode & 0o077
        and LAB.stat().st_uid == os.getuid()
        and all(
            (LAB / name).is_file()
            for name in (
                "venv312/bin/python",
                "llama.cpp-b12977/convert_lora_to_gguf.py",
                "unsloth-0.1.931-beta/unsloth/__init__.py",
            )
        )
        and bool(qwen4.assets(model))
    )


def _step(args, work, filename, env, cancel, progress, *, lock_fd, data=None):
    if cancel.is_set():
        raise Cancelled("Training stopped")
    stage = "Loading Qwen 4" if data else "Converting adapter"
    progress({"stage": stage})
    with tempfile.TemporaryFile(dir=work) as inputs, (work / filename).open("x+b") as log:
        if data:
            inputs.write(json.dumps(data).encode())
            inputs.seek(0)
        process = subprocess.Popen(
            [*SCOPE, args[0], "-I", "-S", "-c", _EXEC_GUARD, str(os.getpid()), str(lock_fd), *args],
            cwd=work,
            env=env,
            stdin=inputs,
            stdout=log,
            stderr=subprocess.STDOUT,
            pass_fds=(lock_fd,),
            start_new_session=True,
            umask=0o077,
        )
        try:
            while process.poll() is None:
                if cancel.wait(0.5):
                    raise Cancelled("Training stopped")
                if data:
                    tail = os.pread(
                        log.fileno(), 8192, max(0, os.fstat(log.fileno()).st_size - 8192)
                    )
                    steps = re.findall(rb"Starting forward pass (\d+)/(\d+)", tail)
                    if steps:
                        done, total = map(int, steps[-1])
                        progress(
                            {
                                "stage": f"Training step {done} of {total}",
                                "done": done - 1,
                                "total": total,
                            }
                        )
            if process.returncode:
                raise RuntimeError(
                    "Qwen 4 trial stopped. Check available memory, short examples in both "
                    "splits and the local log in " + str(work)
                )
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()


def summary(report, meta=None):
    """Report paired held-out losses without any text, source IDs or participant names."""
    before, after = report["holdout_loss_before"], report["holdout_loss_after"]
    if not before or before.keys() != after.keys() or len(before) > 64:
        raise ValueError("Expected matched held-out losses")
    output = {
        "steps": report["steps"],
        "skipped": len(report["skipped_indices"]),
        "held_out": len(after),
        "held_out_improved": sum(after[i] < before[i] for i in before),
        "before": statistics.mean(before.values()),
        "after": statistics.mean(after.values()),
        "seconds": report["duration_s"],
    }
    for field in (
        "peak_scope_memory_mib",
        "peak_host_rss_mib",
        "peak_torch_reserved_mib",
        "setup_rss_released_mib",
        "scope_after_setup_mib",
    ):
        if field in report:
            output[field] = report[field]
    if any(
        type(v) not in (int, float) or not math.isfinite(v) or v < 0
        for v in (*before.values(), *after.values(), *output.values())
    ):
        raise ValueError("Invalid trial metrics")

    # Legacy runs can recover style totals by ID but did not store anonymous groups.
    ids = (meta or {}).get("example_ids", [])
    groups = report.get("style_groups")
    if groups is not None and (
        not isinstance(groups, list)
        or len(groups) != len(ids)
        or any(type(n) is not int or not 0 <= n <= 64 for n in groups)
    ):
        raise ValueError("Invalid style groups")
    indices = [str(i) for i, key in enumerate(ids) if key.startswith("style:") and str(i) in before]
    if indices:

        def stats(keys):
            return {
                "count": len(keys),
                "improved": sum(after[i] < before[i] for i in keys),
                "before": statistics.mean(before[i] for i in keys),
                "after": statistics.mean(after[i] for i in keys),
            }

        style = stats(indices)
        output.update(
            style_held_out=style["count"],
            style_improved=style["improved"],
            style_before=style["before"],
            style_after=style["after"],
        )
        if groups is not None:
            grouped = {}
            for i in indices:
                number = groups[int(i)]
                if not number:
                    raise ValueError("Missing held-out style group")
                grouped.setdefault(number, []).append(i)
            output["style_conversations"] = [
                {"number": number, **stats(keys)} for number, keys in sorted(grouped.items())
            ]
    return output


def latest(model, digest, *, learner=None, include_id=False):
    """With a learner, also consider earlier trials whose examples still have approval."""
    if not installed(model):
        return None
    try:
        runs = nlargest(
            30,
            (p for p in LAB.glob("jarvis-reviewed.*") if not p.is_symlink() and p.is_dir()),
            key=lambda p: p.stat().st_mtime_ns,
        )
    except OSError:
        return None
    historic_checks = 0
    for root in runs:
        folder = root / "candidate"
        try:
            files = [folder / key for key in ("provenance.json", "trial.json")]
            if folder.is_symlink() or any(
                file.is_symlink() or not file.is_file() or file.stat().st_size > 65536
                for file in files
            ):
                continue
            meta, report = [json.loads(file.read_text()) for file in files]
            if (
                meta["mode"] != "reviewed"
                or meta["model"] != model
                or meta["revision"] != qwen4.CHECKPOINTS[model].revision
            ):
                continue
            if meta["digest"] != digest:
                if learner is None or historic_checks >= 3:
                    continue
                historic_checks += 1
                expected = prepare(
                    learner,
                    model,
                    "reviewed",
                    meta["digest"],
                    original_ids=meta["example_ids"],
                    owner_checks=meta.get("owner_checks", False),
                )[1]
                if manifest_without_hash(meta) != expected:
                    continue
            adapter = folder / "adapter-f16.gguf"
            if adapter.is_symlink() or not adapter.is_file() or adapter.stat().st_size > 16 * 2**20:
                continue
            with adapter.open("rb") as handle:
                if hashlib.file_digest(handle, "sha256").hexdigest() != meta["adapter_sha256"]:
                    continue
            info = summary(report, meta)
            if include_id:
                info["adapter_id"] = fingerprint([root.name, meta])
            if learner is not None:
                info["digest"] = meta["digest"]
            return {"directory": str(root), **info}
        except (
            OSError,
            KeyError,
            ValueError,
            TypeError,
            RecursionError,
            OverflowError,
            AttributeError,
        ):
            continue
    return None


def run(
    learner,
    model,
    mode,
    digest=None,
    *,
    cancel=None,
    progress=None,
    original_ids=None,
    owner_checks=False,
):
    if original_ids is not None:
        if mode != "reviewed" or not isinstance(original_ids, list):
            raise ValueError("Only reviewed trials accept a list of pinned examples")
        original_ids = list(original_ids)
    cancel = cancel or threading.Event()
    notify = progress or (lambda event: None)
    python = LAB / "venv312/bin/python"
    converter = LAB / "llama.cpp-b12977/convert_lora_to_gguf.py"
    if not installed(model):
        raise ValueError("Install the verified checkpoint and pinned Qwen 4 training environment")
    assets = qwen4.assets(model)
    _, shard = assets
    with learner._model_lock(evict=False) as lock_fd:
        style_groups = []
        rows, manifest = prepare(
            learner,
            model,
            mode,
            digest,
            original_ids=original_ids,
            style_groups=style_groups,
            for_training=True,
            owner_checks=owner_checks,
        )
        # A rejected dataset should leave a warm chat model alone.
        release_idle(learner.db.path)
        check_resources()
        work = Path(tempfile.mkdtemp(prefix="jarvis-" + mode + ".", dir=LAB))
        if progress is None:
            print(f"Trial directory {work}", flush=True)
        env = {
            "HOME": str(Path.home()),
            "LANG": "C.UTF-8",
            "PATH": "/usr/bin:/bin",
            "PYTHONSAFEPATH": "1",  # Avoid shadowing the stdlib profile module with jarvis/profile.py.
            "PYTHONPATH": str(LAB / "unsloth-0.1.931-beta"),
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
            # Keep compiler workers and per-thread host heaps bounded. The packed
            # planner needs the existing 25 GiB ceiling to size offloaded layers.
            "TORCHINDUCTOR_COMPILE_THREADS": "1",
            "MALLOC_ARENA_MAX": "2",
            "MALLOC_TRIM_THRESHOLD_": str(256 * 1024),
            "UNSLOTH_FROZEN_TABLE_READ_THREADS": "2",
            "PYTORCH_ALLOC_CONF": "expandable_segments:True",
            "OMP_NUM_THREADS": "4",
            "MKL_NUM_THREADS": "4",
            "TOKENIZERS_PARALLELISM": "false",
            **{
                k: os.environ[k]
                for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
                if k in os.environ
            },
        }
        # A failed, cancelled or invalidated trial never publishes a candidate.
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            stage = Path(tmp) / "adapter"
            _step(
                [python, WORKER, shard, stage, "--local-stdin"],
                work,
                "training.log",
                env,
                cancel,
                notify,
                lock_fd=lock_fd,
                data=rows,
            )
            del rows  # The worker's private stdin has closed.
            report_path = stage / "trial.json"
            report = json.loads(report_path.read_text())
            if report["checkpoint"] != shard.name or not report["steps"]:
                raise ValueError("The trial did not train the requested checkpoint")
            if owner_checks and report["skipped_indices"]:
                raise ValueError("The trainer skipped a reviewed reply. Review the selection.")
            if any(style_groups):
                report["style_groups"] = style_groups
                report_path.write_text(json.dumps(report, indent=2) + "\n")
            info = summary(report, manifest)
            adapter = stage / "adapter-f16.gguf"
            _step(
                [
                    python,
                    converter,
                    "--base",
                    stage / "base-config",
                    "--outtype",
                    "f16",
                    "--outfile",
                    adapter,
                    stage,
                ],
                work,
                "convert.log",
                # The pinned converter imports its sibling conversion package.
                # Keep safe path mode and add only the trusted converter root.
                {**env, "PYTHONPATH": str(converter.parent)},
                cancel,
                notify,
                lock_fd=lock_fd,
            )
            with adapter.open("rb") as f:
                manifest["adapter_sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
            refreshed = prepare(
                learner, model, mode, digest, original_ids=original_ids, owner_checks=owner_checks
            )[1]
            if refreshed != manifest_without_hash(manifest):
                raise ValueError("The dataset changed during training. Refresh and try again")
            if cancel.is_set():
                raise Cancelled("Training stopped")
            with (stage / "provenance.json").open("x") as handle:
                os.fchmod(handle.fileno(), 0o600)
                json.dump(manifest, handle, indent=2)
            stage.rename(work / "candidate")
        result = {"directory": str(work), **info}
        if owner_checks:
            result["adapter_id"] = fingerprint([work.name, manifest])
        notify({"stage": "Trial complete"})
        return result


def manifest_without_hash(manifest):
    return {k: v for k, v in manifest.items() if k != "adapter_sha256"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("structure", "reviewed"))
    parser.add_argument("--model", choices=qwen4.CHECKPOINTS, required=True)
    parser.add_argument("--digest")
    args = parser.parse_args()
    if (args.mode == "reviewed") != bool(args.digest):
        parser.error("Use --digest only and always with reviewed mode")
    settings = Settings.from_env()
    os.umask(0o077)
    result = run(
        PersonalLearning(settings, Reader(settings.database)), args.model, args.mode, args.digest
    )
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
