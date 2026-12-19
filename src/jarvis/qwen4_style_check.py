"""Controlled writing checks for one verified local Qwen trial."""

import json
import re
import secrets
import time
from statistics import mean, median

from . import qwen4, qwen4_adapters, qwen4_compare, qwen4_dataset, qwen4_trial, writing_style
from .warm_runner import release_idle

# Fixed fictional situations. No chat messages or example text are interpolated.
# Keep the term checks independent of case, punctuation and the target style.
_PROMPTS = (
    (
        "Tell a friend you're running five minutes late. Mention five minutes and late.",
        (r"\b(?:5|five)\s*min(?:ute)?s?\b", r"\blate\b"),
    ),
    (
        "Confirm you can meet tomorrow at noon. Mention tomorrow and noon.",
        (r"\btomorrow\b", r"\bnoon\b"),
    ),
    (
        "Ask a friend if the package arrived. Mention the package and use the word arrived.",
        (r"\bpackage\b", r"\barrived\b"),
    ),
    (
        "Thank a friend for the book. Include thanks or thank you and mention the book.",
        (r"\bthank(?:s| you)\b", r"\bbook\b"),
    ),
    (
        "Suggest moving a coffee meetup to Friday. Mention coffee and Friday.",
        (r"\bcoffee\b", r"\bfriday\b"),
    ),
    (
        "Tell a friend the train leaves at nine. Mention the train and nine.",
        (r"\btrain\b", r"\b(?:nine|9)\b"),
    ),
)
_SYSTEM = "Write only the requested text message. Do not explain your answer."
_ARMS = ("base", "profile", "adapter")
# Balance first, middle and last positions without assigning LoRA by position.
_ORDER = ((0, 1, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0), (0, 2, 1), (1, 0, 2))


def _profile(learner, manifest, report):
    selected = qwen4_dataset.reviewed_snapshot(learner, manifest["model"], manifest["example_ids"])
    if selected["digest"] != manifest["digest"]:
        raise ValueError("Reviewed replies changed. Refresh Learning.")
    groups = set(selected["holdout_groups"])
    used = [selected["pairs"][i] for i in report["used_indices"]]
    qwen4_dataset.require_clean_split({**selected, "pairs": used})
    sample = writing_style.measure_replies(
        (p["group"], p["answer"])
        for p in used
        if p["id"].startswith("style:") and p["group"] not in groups
    )
    if not sample["ready"]:
        raise ValueError(
            "This trial needs at least five distinct writing replies from two conversations "
            "in its training split. Held-out, skipped and unrelated replies cannot fill a gap."
        )
    return sample


def _select(learner, model, ident, run):
    candidate = qwen4_adapters._candidate(learner, model, run)
    if not candidate or candidate[0].id != ident:
        raise ValueError("The chosen adapter changed or lost approval. Refresh Learning.")
    adapter, _, manifest = candidate
    work = qwen4_trial.LAB / run
    report = json.loads(qwen4_compare.private_bytes(work / "candidate/trial.json", 65536))
    assets = qwen4.assets(model)
    if not assets:
        raise ValueError("Install the matching native Qwen checkpoint first.")
    qwen4_adapters._validate_report(report, manifest, assets[1])
    sample = _profile(learner, manifest, report)
    return adapter, sample, (report["used_indices"], report["skipped_indices"])


def _result(choice, patterns, elapsed):
    message = choice.get("message") or {}
    text = message.get("content")
    complete = (
        choice.get("finish_reason") == "stop"
        and not message.get("tool_calls")
        and isinstance(text, str)
        and bool(text.strip())
    )
    if not complete:
        return {"ms": elapsed, "passed": False, "traits": None}
    text = text.strip()
    # Measure each reply independently. Repetition should count in this sample.
    traits = writing_style.measure_replies([("synthetic", text)])
    passed = all(re.search(pattern, text, re.I) for pattern in patterns)
    return {"ms": elapsed, "passed": passed, "traits": traits}


def _summarize(rows, sample):
    complete = [row["traits"] for row in rows if row["traits"]]
    gaps = []
    for name in ("lowercase_pct", "punctuated_pct", "emoji_pct"):
        observed = [item[name] for item in complete if item[name] is not None]
        if sample[name] is not None and observed:
            gaps.append(abs(sample[name] - mean(observed)))
    return {
        "complete": len(complete),
        "passed": sum(row["passed"] for row in rows),
        "median_ms": round(median(row["ms"] for row in rows)),
        "median_words": median(item["median_words"] for item in complete) if complete else None,
        "format_match_pct": round(100 - mean(gaps)) if gaps else None,
    }


def _ask(address, model, task, arm, hint):
    system = _SYSTEM + ("\n" + hint if arm == "profile" else "")
    messages = [{"role": "system", "content": system}, {"role": "user", "content": task}]
    return qwen4_compare.chat(
        address, model, task, int(arm == "adapter"), messages=messages, max_tokens=96
    )


def _measure(address, model, sample, cancel, progress):
    hint = writing_style.draft_hint(sample)
    results = {key: [] for key in _ARMS}
    total = len(_PROMPTS) * len(_ARMS)
    for index, ((task, patterns), order) in enumerate(zip(_PROMPTS, _ORDER, strict=True)):
        for position, which in enumerate(order):
            qwen4_compare._check_cancel(cancel)
            arm = _ARMS[which]
            done = index * len(_ARMS) + position
            progress({"stage": "Checking writing", "done": done, "total": total})
            started = time.monotonic()
            choice = _ask(address, model, task, arm, hint)
            elapsed = (time.monotonic() - started) * 1000
            qwen4_compare._check_cancel(cancel)
            results[arm].append(_result(choice, patterns, elapsed))
    return {key: _summarize(rows, sample) for key, rows in results.items()}


def validate_task(question):
    if (
        not isinstance(question, str)
        or not question.strip()
        or len(question) > 400
        or "<|" in question
        or "\x00" in question
        or any(0xD800 <= ord(ch) <= 0xDFFF for ch in question)
    ):
        raise ValueError("Enter a fresh writing request of 1 to 400 characters.")


def _blind(address, model, sample, cancel, progress, question):
    # No submitted text, model output or identifying labels in progress messages.
    hint = writing_style.draft_hint(sample)
    order = list(_ARMS)
    secrets.SystemRandom().shuffle(order)
    drafts = []
    for arm in order:
        qwen4_compare._check_cancel(cancel)
        progress({"stage": "Drafting replies", "done": len(drafts), "total": len(order)})
        choice = _ask(address, model, question, arm, hint)
        qwen4_compare._check_cancel(cancel)
        message = choice.get("message") or {}
        text = message.get("content")
        if (
            choice.get("finish_reason") not in ("stop", "length")
            or message.get("tool_calls")
            or not isinstance(text, str)
            or not text.strip()
            or len(text) > 4096
        ):
            raise ValueError("One draft was unavailable. Try a shorter writing request.")
        drafts.append(
            {"arm": arm, "answer": text.strip(), "truncated": choice["finish_reason"] == "length"}
        )
    return drafts


def blind_draft(learner, model, adapter_id, cancel, progress, question):
    validate_task(question)
    return _compare(learner, model, adapter_id, cancel, progress, question)


def evaluate(learner, model, adapter_id, cancel, progress):
    return _compare(learner, model, adapter_id, cancel, progress, None)


def _compare(learner, model, adapter_id, cancel, progress, question):
    """Exact local checkpoint, one runner and no durable change to adapter status."""
    qwen4_adapters._model(model)
    if not isinstance(adapter_id, str) or not qwen4_adapters._ID.fullmatch(adapter_id):
        raise ValueError("Choose a reviewed Qwen 4 adapter to compare")
    with learner._model_lock(evict=False):
        qwen4_compare._check_cancel(cancel)
        _, saved = qwen4_adapters._catalog(learner, model)
        if adapter_id not in saved:
            raise ValueError("This adapter is no longer available. Refresh Learning.")
        run = saved[adapter_id]["run"]
        adapter, sample, split = _select(learner, model, adapter_id, run)
        qwen4_compare._check_cancel(cancel)
        progress({"stage": "Loading Qwen 4 for the comparison"})
        release_idle(learner.db.path)
        with qwen4_compare.runner(model, adapter.data, cancel) as address:
            if question is None:
                arms = _measure(address, model, sample, cancel, progress)
            else:
                drafts = _blind(address, model, sample, cancel, progress, question)
        qwen4_compare._check_cancel(cancel)
        _, fresh, current = _select(learner, model, adapter_id, run)
        if sample != fresh or split != current:
            raise ValueError("Training selection changed during comparison. Refresh Learning.")
        qwen4_compare._check_cancel(cancel)
        if question is not None:
            progress({"stage": "Drafts ready", "done": 3, "total": 3})
            return {"drafts": drafts}
        total = len(_PROMPTS) * len(_ARMS)
        progress({"stage": "Writing comparison finished", "done": total, "total": total})
        return {
            "prompts": len(_PROMPTS),
            "skipped": len(split[1]),
            "sample": {key: sample[key] for key in ("replies", "threads", "median_words")},
            "arms": arms,
        }
