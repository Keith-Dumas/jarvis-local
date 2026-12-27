"""Prepare a private, reviewed text dataset for Qwen 4 fine-tuning."""

import json
import os
import re
import tempfile
import unicodedata
import uuid
from pathlib import Path

from . import qwen4, qwen4_lengths
from .personal_learning import _sync, fingerprint
from .qwen4_worker import MAX_SEQUENCE_LENGTH

BASE = "Qwen/Qwen4-35B-A3B"
FORMAT = 1


def _checkpoint(model):
    if not isinstance(model, str) or model not in qwen4.CHECKPOINTS:
        raise ValueError("Choose a supported Qwen 4 checkpoint")
    checkpoint = qwen4.CHECKPOINTS[model]
    return {
        "model": model,
        "base": BASE,
        "quant": qwen4.QUANT,
        "quant_source": checkpoint.source,
        "quant_revision": checkpoint.revision,
    }


def _preview(selection, model):
    checkpoint = _checkpoint(model)
    pairs = selection["pairs"]
    groups = sorted({pair["group"] for pair in pairs}, key=fingerprint)
    holdout = set(groups[: max(1, len(groups) // 5)]) if len(groups) > 1 else set()
    fits = sum(pair["group"] not in holdout for pair in pairs)
    # Preserve existing stock previews. Other checkpoints pin the exact GGUF source too.
    identity = {"base": BASE, "revision": checkpoint["quant_revision"]}
    if model != qwen4.MODEL:
        identity = checkpoint
    return {
        **selection,
        **checkpoint,
        "available": False,
        "trainable": False,
        "dataset_export": True,
        "digest": fingerprint({"format": FORMAT, **identity, "pairs": pairs}),
        "train_count": fits,
        "evaluation_count": len(pairs) - fits,
        "holdout_groups": sorted(holdout),
    }


def preview(learner, model=qwen4.MODEL):
    return _preview(learner.preview(), model)


def comparison_keys(pairs):
    """Give the browser local equality labels so it can check any subset.

    Labels refer only to this preview. They are never persisted in a digest,
    artifact or report. Keep punctuation and word order distinct.
    """
    labels = {}

    def label(text):
        normalized = " ".join(unicodedata.normalize("NFKC", text).casefold().split())
        return labels.setdefault(normalized, len(labels))

    return [(label(p["question"]), label(p["answer"])) for p in pairs]


def has_split_overlap(selection, fit=None):
    """Ignore overlong examples only when the exact tokenizer excluded them."""
    pairs = selection["pairs"]
    groups = set(selection["holdout_groups"])
    train, test = set(), set()
    for i, (pair, key) in enumerate(zip(pairs, comparison_keys(pairs), strict=True)):
        if fit and fit["lengths"][i] > fit["limit"]:
            continue
        (test if pair["group"] in groups else train).add(key)
    return not train.isdisjoint(test)


def require_clean_split(selection, fit=None):
    if has_split_overlap(selection, fit):
        raise ValueError(
            "The same prompt and reply appear in both training and evaluation. "
            "In Learning, open Automatic Qwen training and uncheck one copy."
        )


def trial_fit(model, pairs, holdout_groups):
    """Show how much of this exact export the bounded GGUF pilot can use."""
    lengths = qwen4_lengths.preflight(model, pairs)
    if lengths is None:
        return None
    holdout = set(holdout_groups)
    fit = [
        p["group"] in holdout
        for p, n in zip(pairs, lengths, strict=True)
        if n <= MAX_SEQUENCE_LENGTH
    ]
    return {
        "limit": MAX_SEQUENCE_LENGTH,
        "lengths": lengths,
        "train_count": fit.count(False),
        "evaluation_count": fit.count(True),
        "skipped": len(pairs) - len(fit),
    }


def reply_platforms(db, pairs):
    """Label already reviewed owner replies without changing legacy dataset digests."""
    records = [p["id"][6:] for p in pairs if p["id"].startswith("style:")]
    if not records:
        return {}
    placeholders = ",".join("?" for _ in records)
    return {
        "style:" + record: platform
        for record, platform in db.execute(
            f"SELECT id,platform FROM import_records WHERE id IN ({placeholders}) "
            "AND platform IN ('chatgpt','instagram')",
            records,
        )
    }


def reviewed_snapshot(learner, model, ids, *, owner_only=False):
    """Rebuild a past trial in the original order from still-authorized records."""
    if (
        not isinstance(ids, list)
        or not 2 <= len(ids) <= 64
        or not all(
            isinstance(i, str)
            and re.fullmatch(r"chat:[1-9][0-9]{0,18}|(?:grounded|style|recall):[0-9a-f]{64}", i)
            for i in ids
        )
        or len(ids) != len(set(ids))
    ):
        raise ValueError("Invalid saved training selection")
    chat = [int(i[5:]) for i in ids if i.startswith("chat:")]
    source = [i for i in ids if not i.startswith("chat:")]
    if any(i >= 2**63 for i in chat):
        raise ValueError("Invalid saved chat identifier")
    if owner_only and any(not i.startswith("style:") for i in ids):
        raise ValueError("Select only reviewed ChatGPT and Instagram writing replies.")
    with learner.db.connect() as db:
        db.execute("BEGIN")
        rows = learner._chat(db, chat) + learner._source(db, source)
        current = {pair["id"]: pair for pair in learner._usable_pairs(rows)}
        if owner_only and len(reply_platforms(db, current.values())) != len(current):
            raise ValueError("Select only reviewed ChatGPT and Instagram writing replies.")
    if set(current) != set(ids):
        raise ValueError("Some trial examples changed or lost approval")
    return _preview({"pairs": [current[i] for i in ids]}, model)


def export(learner, digest, model=qwen4.MODEL):
    return _export(learner, digest, (model,))


def export_by_digest(learner, digest):
    """Resolve a digest-only dashboard request against one approved snapshot."""
    return _export(learner, digest, qwen4.CHECKPOINTS)


def _export(learner, digest, models):
    if not isinstance(digest, str) or len(digest) != 64:
        raise ValueError("Refresh the Qwen 4 preview to get a dataset digest.")
    current = learner.preview()
    for model in models:
        selection = _preview(current, model)
        if selection["digest"] == digest:
            break
    else:
        raise ValueError("The checkpoint or approved examples changed. Refresh the Qwen 4 preview.")
    if not selection["pairs"]:
        raise ValueError("Approve at least one example before exporting a dataset")

    holdout = set(selection["holdout_groups"])
    rows = {"train.jsonl": [], "validation.jsonl": []}
    example_ids = {name: [] for name in rows}
    for pair in selection["pairs"]:
        part = "validation.jsonl" if pair["group"] in holdout else "train.jsonl"
        rows[part].append(
            {
                "messages": [
                    {"role": "user", "content": pair["question"]},
                    {"role": "assistant", "content": pair["answer"]},
                ]
            }
        )
        example_ids[part].append({"id": pair["id"], "group": pair["group"]})

    root = learner.settings.home / "learning-datasets"
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise ValueError("Learning datasets require a private local directory")
    output = root / ("qwen4-" + uuid.uuid4().hex)
    manifest = {
        "format": FORMAT,
        **_checkpoint(model),
        "digest": digest,
        "examples": example_ids,
    }
    with tempfile.TemporaryDirectory(prefix=".export-", dir=root) as temporary:
        stage = Path(temporary) / "dataset"
        stage.mkdir(mode=0o700)
        for name, entries in rows.items():
            _write(
                stage / name, "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in entries)
            )
        _write(stage / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        if preview(learner, model)["digest"] != digest:
            raise ValueError(
                "The approved examples changed during export. Refresh the Qwen 4 preview."
            )
        _sync(stage)
        stage.rename(output)
        _sync(root)
    return {
        "model": model,
        "directory": str(output),
        "train_count": selection["train_count"],
        "evaluation_count": selection["evaluation_count"],
    }


def _write(path, contents):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        file.write(contents)
        file.flush()
        os.fsync(file.fileno())
