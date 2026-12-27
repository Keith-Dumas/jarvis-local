"""One local training plan per trusted checkpoint, pinned to a reviewed selection."""

import json
import re
import threading
import uuid

from . import model_drop, qwen4, qwen4_adapters, qwen4_dataset, qwen4_trial
from .database import utc_now
from .streaming import Cancelled

PREFIX = "learning_qwen_plan:"
PENDING = {"waiting", "idle"}


def validate_model(model):
    if not isinstance(model, str) or model not in qwen4.CHECKPOINTS:
        raise ValueError("Select a supported Qwen 4 checkpoint")


class Plans:
    def __init__(self, jobs):
        self.jobs = jobs
        self.lock = threading.RLock()
        self.observed = {}
        self.message = {}

    def _load(self, model):
        with self.jobs.db.connect() as c:
            row = c.execute(
                "SELECT value FROM app_settings WHERE name=?", (PREFIX + model,)
            ).fetchone()
        if row:
            try:
                plan = json.loads(row[0])
                if plan["state"] == "off":
                    return {"state": "off"}
                if (
                    plan["state"]
                    in (*PENDING, "running", "stopped", "complete", "blocked", "error")
                    and plan["trigger"] in ("drop", "installed")
                    and type(plan.get("owner_checks", False)) is bool
                    and isinstance(plan["key"], str)
                    and re.fullmatch("[a-f0-9]{32}", plan["key"])
                    and isinstance(plan["digest"], str)
                    and re.fullmatch("[a-f0-9]{64}", plan["digest"])
                    and isinstance(plan["ids"], list)
                    and 2 <= len(plan["ids"]) <= 64
                    and all(isinstance(i, str) for i in plan["ids"])
                    and len(plan["ids"]) == len(set(plan["ids"]))
                    and type(plan["training"]) is int
                    and type(plan["held_out"]) is int
                    and plan["training"] > 0
                    and plan["held_out"] > 0
                    and len(plan["ids"]) == plan["training"] + plan["held_out"]
                ):
                    return {
                        k: plan[k]
                        for k in (
                            "key",
                            "state",
                            "trigger",
                            "owner_checks",
                            "digest",
                            "ids",
                            "training",
                            "held_out",
                            "updated",
                            "reason",
                        )
                        if k in plan
                    }
            except (KeyError, ValueError, TypeError, RecursionError):
                pass
            return {"state": "off", "reason": "Saved plan unreadable. Choose a new selection."}
        return {"state": "off"}

    def selection(self, model, pairs):
        """Map a saved selection onto only the still-visible, approved examples."""
        validate_model(model)
        saved = self._load(model)
        if saved["state"] == "off":
            return None
        ids = set(saved["ids"])
        return {
            "trigger": saved["trigger"],
            "owner_checks": saved.get("owner_checks", False),
            "total": len(ids),
            "indices": [i for i, pair in enumerate(pairs) if pair["id"] in ids],
        }

    def _save(self, model, plan):
        plan["updated"] = utc_now()
        with self.jobs.db.connect() as c:
            c.execute(
                "INSERT OR REPLACE INTO app_settings(name,value) VALUES (?,?)",
                (PREFIX + model, json.dumps(plan)),
            )
        self.message.pop(model, None)

    def status(self, model):
        validate_model(model)
        with self.lock:
            plan = self._load(model)
            current = self.jobs.job or {}
            if plan["state"] == "running" and (
                current.get("plan") != plan["key"] or current.get("state") != "running"
            ):
                plan = {
                    **plan,
                    "state": "interrupted",
                    "reason": "The service stopped. Review and re-enable this plan.",
                }
            if model in self.message:
                plan["reason"] = self.message[model]
            try:
                drop = model_drop.inspect(model)
            except (ValueError, OSError):
                drop = {
                    "folder": str(model_drop.DROP),
                    "files": model_drop.names(model),
                    "ready": False,
                    "present": 0,
                    "error": "Check file size, ownership and directory permissions.",
                }
            drop.pop("stamps", None)
            return {
                "model": model,
                "installed": qwen4_trial.installed(model),
                "drop": drop,
                "plan": {k: v for k, v in plan.items() if k not in {"key", "ids"}},
            }

    def configure(self, model, trigger, digest, ids, *, owner_checks=False):
        validate_model(model)
        if type(owner_checks) is not bool:
            raise ValueError("Choose whether to test approved owner replies")
        if trigger not in ("drop", "installed"):
            raise ValueError("Choose model drop or installed model")
        if trigger == "installed" and not qwen4_trial.installed(model):
            raise ValueError("Select an installed training checkpoint")
        learner = self.jobs.backend
        preview = qwen4_dataset.preview(learner, model)
        if not isinstance(digest, str) or preview["digest"] != digest:
            raise ValueError("The reviewed dataset changed. Open the preview again.")
        selected = qwen4_dataset.reviewed_snapshot(learner, model, ids, owner_only=owner_checks)
        # Require the exact order, text and group IDs from this displayed preview.
        if selected["pairs"] != [p for p in preview["pairs"] if p["id"] in ids]:
            raise ValueError("Choose examples from the current preview in display order.")
        if not selected["evaluation_count"] or not selected["train_count"]:
            raise ValueError("Choose examples from at least two conversation or source groups")
        qwen4_dataset.require_clean_split(selected)
        if qwen4_trial.installed(model):
            fit = qwen4_dataset.trial_fit(model, selected["pairs"], selected["holdout_groups"])
            if not fit or fit["skipped"]:
                raise ValueError("Check that every selected example fits before enabling training.")
        if trigger == "drop":
            model_drop.ensure_folder(learner.settings)
        plan = {
            "key": uuid.uuid4().hex,
            "state": "waiting" if trigger == "drop" else "idle",
            "ids": ids,
            "digest": selected["digest"],
            "trigger": trigger,
            "owner_checks": owner_checks,
            "training": selected["train_count"],
            "held_out": selected["evaluation_count"],
        }
        with self.lock:
            if (self.jobs.job or {}).get("state") == "running":
                raise ValueError("Wait for the current Learning job before changing the plan")
            self._save(model, plan)
            self.observed.pop(model, None)
            self.jobs.touch()
        return self.status(model)

    def disable(self, model):
        validate_model(model)
        with self.lock:
            current = self._load(model)
            with self.jobs.lock:
                job = self.jobs.job or {}
                if (
                    current.get("key")
                    and current["key"] == job.get("plan")
                    and job.get("state") == "running"
                ):
                    self.jobs.cancel.set()
            self._save(model, {"state": "off"})
            self.observed.pop(model, None)
        return self.status(model)

    def _update(self, model, plan, **fields):
        # A new plan or a second service must not launch or complete this job
        # twice. Compare-and-set also preserves a concurrent Disable action.
        expected = plan["state"] if fields["state"] == "running" else "running"
        updated = {**plan, **fields, "updated": utc_now()}
        with self.lock, self.jobs.db.connect() as c:
            changed = c.execute(
                """UPDATE app_settings SET value=? WHERE name=?
                   AND json_extract(value,'$.key')=? AND json_extract(value,'$.state')=?""",
                (json.dumps(updated), PREFIX + model, plan["key"], expected),
            )
            if changed.rowcount != 1:
                raise Cancelled("Plan replaced")
            self.message.pop(model, None)

    def _work(self, model, plan, stamps, cancel, progress):
        learner = self.jobs.backend
        digest = plan["digest"]
        self._update(model, plan, state="running")
        try:
            if cancel.is_set():
                raise Cancelled("Plan stopped")
            # Check for revoked or changed examples before doing any heavyweight work.
            owner_checks = plan.get("owner_checks", False)
            selected = qwen4_dataset.reviewed_snapshot(
                learner, model, plan["ids"], owner_only=owner_checks
            )
            if selected["digest"] != digest:
                raise ValueError(
                    "Reviewed text or training groups changed. Review this plan again."
                )
            existing = qwen4_trial.latest(model, digest, include_id=owner_checks)
            if existing and not owner_checks:
                self._update(
                    model,
                    plan,
                    state="complete",
                    reason="This checkpoint already has a trial for this selection.",
                )
                return existing
            qwen4_dataset.require_clean_split(selected)
            verified = model_drop.prepare(model, plan["trigger"], stamps, cancel, progress)
            if cancel.is_set():
                raise Cancelled("Plan stopped")
            if not qwen4_trial.installed(model):
                raise ValueError("The local Qwen 4 training environment is missing")
            fit = qwen4_dataset.trial_fit(model, selected["pairs"], selected["holdout_groups"])
            if not fit or fit["skipped"] or not fit["train_count"] or not fit["evaluation_count"]:
                raise ValueError(
                    "Every selected example must fit. Review the token counts before re-enabling."
                )
            model_drop.check_installed(model, verified)
            if cancel.is_set():
                raise Cancelled("Plan stopped")
            output = existing or qwen4_trial.run(
                learner,
                model,
                "reviewed",
                digest,
                original_ids=plan["ids"],
                owner_checks=owner_checks,
                cancel=cancel,
                progress=progress,
            )
            if owner_checks:
                if cancel.is_set():
                    raise Cancelled("Plan stopped")
                model_drop.check_installed(model, verified)
                progress({"stage": "Verifying writing and tool checks"})
                details = qwen4_adapters.check_plan(
                    learner, model, digest, output, cancel, progress
                )
                if cancel.is_set():
                    raise Cancelled("Plan stopped")
                block = details["activation_block"]
                reason = block or "Review the results in Personal chat adapters before switching."
                self._update(
                    model,
                    plan,
                    state="blocked" if block else "complete",
                    reason=f"Adapter {details['id'][:10]}. {reason}",
                )
                progress({"stage": "Activation blocked" if block else "Checks complete"})
                return {**output, **details}
            self._update(
                model,
                plan,
                state="complete",
                reason="Candidate ready. Evaluate it before activation.",
            )
            return output
        except Exception as exc:
            # Cancelling a running evaluator can close the runner's socket before
            # it returns a result. Preserve the stop request in the saved plan.
            if cancel.is_set() or isinstance(exc, (Cancelled, InterruptedError)):
                self._update(
                    model,
                    plan,
                    state="stopped",
                    reason="Stopped. Re-enable to try again when idle.",
                )
                raise
            reason = (
                str(exc)[:300]
                if isinstance(exc, (ValueError, RuntimeError))
                else "Check the model files and available RAM."
            )
            self._update(model, plan, state="error", reason=reason)
            raise

    def start_ready(self):
        # Called only after the ordinary idle, chat, importer and background job checks.
        # No automatic retry on training errors or an interrupted job.
        with self.lock:
            for model in qwen4.CHECKPOINTS:
                plan = self._load(model)
                if plan["state"] not in PENDING:
                    continue
                stamps = None
                if plan["trigger"] == "drop":
                    try:
                        drop = model_drop.inspect(model)
                    except (OSError, ValueError):
                        self.observed.pop(model, None)
                        self.message[model] = "Check the two model files and folder permissions."
                        continue
                    if not drop["ready"]:
                        self.observed.pop(model, None)
                        self.message[model] = "Waiting for both model parts."
                        continue
                    stamps = drop["stamps"]
                    if stamps != self.observed.get(model):
                        self.observed[model] = stamps
                        self.message[model] = (
                            "Waiting for a second scan to confirm the files are stable."
                        )
                        continue
                if self.jobs.app.warm.snapshot() is not None:
                    self.message[model] = "Waiting for the idle chat model to unload."
                    continue
                try:
                    qwen4_trial.check_resources()
                except ValueError as exc:
                    self.message[model] = str(exc)
                    continue
                self.jobs._run(
                    "qwen-trial",
                    lambda cancel, progress: self._work(model, plan, stamps, cancel, progress),
                    idle=True,
                    model=model,
                    digest=plan["digest"],
                    plan=plan["key"],
                )
                return True
        return False
