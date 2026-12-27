"""Manual selection of reviewed, checkpoint-specific Qwen 4 personal chat adapters."""

import json
import os
import re
import stat
import struct
from dataclasses import dataclass, field
from heapq import nlargest
from pathlib import Path

from . import qwen4, qwen4_compare, qwen4_trial
from .personal_learning import PersonalLearning, fingerprint
from .warm_runner import release_idle

_SETTING = "qwen4_chat_adapter:"
_RUN = re.compile(r"jarvis-reviewed\.[A-Za-z0-9_-]{1,64}")
_ID = re.compile(r"[a-f0-9]{64}")
_INVALID = (OSError, KeyError, ValueError, TypeError, OverflowError, RecursionError, AttributeError)


@dataclass(frozen=True)
class ChatAdapter:
    id: str
    model: str
    data: bytes = field(repr=False)


def _model(model):
    if not isinstance(model, str) or model not in qwen4.CHECKPOINTS:
        raise ValueError("Choose a supported Qwen 4 checkpoint")


def _recent():
    """Accept only private local training runs. Never take a path from the caller."""
    try:
        lab = qwen4_trial.LAB
        info = lab.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return []
        with os.scandir(lab) as entries:
            runs = (
                (e.stat(follow_symlinks=False).st_mtime_ns, e.name)
                for e in entries
                if _RUN.fullmatch(e.name) and e.is_dir(follow_symlinks=False)
            )
            return [name for _, name in nlargest(30, runs)]
    except OSError:
        return []


def _selection(db, model):
    _model(model)
    with db.connect() as c:
        row = c.execute(
            "SELECT value FROM app_settings WHERE name=?", (_SETTING + model,)
        ).fetchone()
    if row is None:
        return None, None, False
    try:
        refs = json.loads(row[0])
        for ref in (refs["active"], refs["previous"]):
            if ref is not None and (
                set(ref) != {"id", "run"}
                or not _ID.fullmatch(ref["id"])
                or not _RUN.fullmatch(ref["run"])
            ):
                raise ValueError
        return refs["active"], refs["previous"], False
    except _INVALID:
        # A damaged preference must never prevent a return to the base model.
        return None, None, True


def _validate_report(report, manifest, checkpoint):
    before, after = report["holdout_loss_before"], report["holdout_loss_after"]
    used, skipped = report["used_indices"], report["skipped_indices"]
    total = len(manifest["example_ids"])
    held = {str(i) for i in manifest["holdout_indices"] if i in used}
    if (
        report["checkpoint"] != checkpoint.name
        or not isinstance(used, list)
        or not isinstance(skipped, list)
        or any(type(i) is not int for i in used + skipped)
        or sorted(used + skipped) != list(range(total))
        or type(report["steps"]) is not int
        or report["steps"] != len(used) - len(held)
        or report["steps"] < 1
        or not held
        or set(before) != held
        or set(after) != held
    ):
        raise ValueError("Incomplete training or holdout results")
    return qwen4_trial.summary(report, manifest)


def _activation_block(summary, evaluation, work, *, require_checks=False):
    """Only a verified comparison can mark a previous pass as a regression."""
    if summary["after"] > summary["before"]:
        return "Held-out loss increased. Keep the base model and review the training examples."
    if summary.get("style_after", 0) > summary.get("style_before", 0):
        return "Held-out writing style loss increased. Review the selected replies."
    if evaluation is None:
        # A failed integrity check must not downgrade to an untested trial.
        try:
            (work / "candidate/evaluation.json").lstat()
        except FileNotFoundError:
            if require_checks:
                return "Complete Test writing and tools before using this adapter."
            return None
        return "The stored writing and tool checks could not be verified. Run them again."
    if evaluation["regressions"]:
        return "The adapter failed checks that the base model passed. Review the regressions."
    return None


def _candidate(learner, model, run, *, metadata_only=False):
    try:
        if not _RUN.fullmatch(run):
            return None
        work = qwen4_trial.LAB / run
        # Reconstruct the original train/holdout split from live approvals and
        # verify the model revision, quantization, permissions and adapter digest.
        manifest, data, _ = qwen4_compare.load_trial(learner, work, header_only=metadata_only)
        if manifest["mode"] != "reviewed" or manifest["model"] != model:
            return None
        assets = qwen4.assets(model)
        if assets is None or len(data) < 24:
            return None
        magic, version, tensors, metadata = struct.unpack_from("<4sIQQ", data)
        if magic != b"GGUF" or version != 3 or not 0 < tensors <= 4096 or not 0 < metadata <= 4096:
            return None
        report = json.loads(qwen4_compare.private_bytes(work / "candidate/trial.json", 65536))
        summary = _validate_report(report, manifest, assets[1])
        ident = fingerprint([run, manifest])
        details = {
            **summary,
            "id": ident,
            "digest": manifest["digest"],
            "adapter_sha256": manifest["adapter_sha256"],
        }
        evaluation = qwen4_compare.read_evaluation(work, manifest)
        details["evaluation"] = evaluation
        details["activation_block"] = _activation_block(
            summary, evaluation, work, require_checks=manifest.get("owner_checks", False)
        )
        adapter = None if metadata_only else ChatAdapter(ident, model, data)
        return adapter, details, manifest
    except _INVALID:
        return None


def _catalog(learner, model):
    active, previous, broken = _selection(learner.db, model)
    runs = _recent()
    for ref in (active, previous):
        if ref and ref["run"] not in runs:
            runs.append(ref["run"])
    candidates = []
    saved = {}
    usable = set()
    for run in runs:
        result = _candidate(learner, model, run, metadata_only=True)
        if result:
            _, details, _ = result
            ident = details["id"]
            saved[ident] = {"id": ident, "run": run}
            candidates.append(details)
            if not details["activation_block"]:
                usable.add(ident)
    return {
        "model": model,
        "active": active["id"] if active and active["id"] in usable else None,
        "previous": previous["id"] if previous and previous["id"] in usable else None,
        "blocked": broken or bool(active and active["id"] not in usable),
        "candidates": candidates,
    }, saved


def status(learner, model):
    """Public metadata only. Exclude file paths, source IDs and training text."""
    return _catalog(learner, model)[0]


def _switch(learner, model, ident, *, restore=False):
    _model(model)
    if ident is not None and (not isinstance(ident, str) or not _ID.fullmatch(ident)):
        raise ValueError("Select a reviewed Qwen 4 chat adapter")
    # Serialize with chat, preloads and training. Rejecting an adapter or
    # re-selecting the same version must not evict the current runner.
    with learner._model_lock(evict=False):
        info, saved = _catalog(learner, model)
        if restore:
            ident = info["previous"]
        if ident is not None and ident not in saved:
            raise ValueError("Refresh Learning and select a still-approved adapter for this model")
        for row in info["candidates"]:
            if row["id"] == ident and row["activation_block"]:
                raise ValueError("Activation blocked. " + row["activation_block"])
        if ident == info["active"] and not info["blocked"]:
            return info
        release_idle(learner.db.path)
        prior = info["active"]
        value = {"active": saved.get(ident), "previous": saved.get(prior)}
        with learner.db.connect() as c:
            c.execute(
                "INSERT INTO app_settings(name,value) VALUES(?,?) "
                "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                (_SETTING + model, json.dumps(value)),
            )
        return {**info, "active": ident, "previous": prior, "blocked": False}


def activate(learner, model, adapter_id):
    """Selecting None explicitly returns to this checkpoint's base weights."""
    return _switch(learner, model, adapter_id)


def rollback(learner, model):
    return _switch(learner, model, None, restore=True)


def evaluate(learner, model, adapter_id, cancel, progress):
    """Evaluate an exact approved run even if another run used the same dataset."""
    _model(model)
    if not isinstance(adapter_id, str) or not _ID.fullmatch(adapter_id):
        raise ValueError("Choose a reviewed Qwen 4 adapter to evaluate")
    with learner._model_lock():
        qwen4_compare._check_cancel(cancel)
        _, saved = _catalog(learner, model)
        if adapter_id in saved:
            run = saved[adapter_id]["run"]
            result = _candidate(learner, model, run)
            if result and result[0].id == adapter_id:
                adapter, _, manifest = result
                return qwen4_compare._extended(
                    learner, qwen4_trial.LAB / run, manifest, adapter.data, cancel, progress
                )
        raise ValueError("This trial changed or lost approval. Refresh Learning.")


def check_plan(learner, model, digest, trial, cancel, progress):
    """Check the pinned trial once. Never overwrite prior checks or change the selection."""
    work = Path(trial["directory"])
    if work.parent != qwen4_trial.LAB:
        raise ValueError("Choose a trial inside the local Qwen lab")
    with learner._model_lock(evict=False):
        qwen4_compare._check_cancel(cancel)
        result = _candidate(learner, model, work.name)
        if not result or result[1]["digest"] != digest:
            raise ValueError("This trial changed or lost approval. Refresh Learning.")
        adapter, details, manifest = result
        if adapter.id != trial["adapter_id"] or details["skipped"]:
            raise ValueError("The adapter or the examples used differ from this plan.")
        if details["evaluation"]:
            return details
        active, _, broken = _selection(learner.db, model)
        if broken or (active and active["id"] == adapter.id):
            raise ValueError("Review the active adapter manually before testing it.")
        try:
            (work / "candidate/evaluation.json").lstat()
        except FileNotFoundError:
            pass
        else:
            raise ValueError("The saved checks could not be verified. Run them again manually.")
        qwen4_compare._check_cancel(cancel)
        release_idle(learner.db.path)
        qwen4_compare._extended(learner, work, manifest, adapter.data, cancel, progress)
        qwen4_compare._check_cancel(cancel)
        fresh = _candidate(learner, model, work.name, metadata_only=True)
        if not fresh or fresh[1]["id"] != adapter.id or not fresh[1]["evaluation"]:
            raise ValueError("The writing and tool checks could not be verified.")
        return fresh[1]


def current(agent, model):
    """Pin verified bytes for one personal turn. Fall back to base on invalidation."""
    active, _, broken = _selection(agent.database, model)
    if not active:
        return None, broken
    learner = PersonalLearning(agent.settings, agent.database)
    result = _candidate(learner, model, active["run"])
    if not result or active["id"] != result[0].id or result[1]["activation_block"]:
        return None, True
    return result[0], False
