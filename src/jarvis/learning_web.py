"""Local dataset review and bounded training jobs for the authenticated interface."""

import json
import re
import threading
import time
from urllib.parse import parse_qs, urlsplit

from . import (
    learning_recall,
    qwen4,
    qwen4_adapters,
    qwen4_compare,
    qwen4_dataset,
    qwen4_style_check,
    qwen4_trial,
    writing_style,
)
from .auto_learning import Plans, validate_model
from .learning_coverage import coverage
from .learning_dataset import LearningDataset
from .learning_review import approve_batch, instagram_sample, new_conversations
from .model_controls import read_policy
from .personal_learning import PersonalLearning, fingerprint
from .projects import ProjectService
from .routing import QWEN_POLICIES
from .streaming import Cancelled
from .training_models import DEFAULT_TRAINING_MODEL

IDLE_PREFERENCE = "learning_idle_training"
IDLE_DELAY = 300


class LearningJobs:
    def __init__(self, app):
        self.app = app
        self.db = app.agent.database
        self.backend = PersonalLearning(app.agent.settings, self.db)
        self.dataset = LearningDataset(self.db)
        self.plans = Plans(self)
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.cancel = threading.Event()
        self.worker = None
        self.scheduler = None
        self.job = None
        self.last_active = time.monotonic()

    def touch(self):
        self.last_active = time.monotonic()

    def preferences(self):
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT value FROM app_settings WHERE name=?", (IDLE_PREFERENCE,)
            ).fetchone()
        defaults = {"enabled": False, "minimum_new_examples": 8, "model": DEFAULT_TRAINING_MODEL}
        return {**defaults, **json.loads(row[0])} if row else defaults

    def set_preferences(self, enabled, minimum_new_examples, model=DEFAULT_TRAINING_MODEL):
        if (
            type(enabled) is not bool
            or type(minimum_new_examples) is not int
            or not (5 <= minimum_new_examples <= 64)
        ):
            raise ValueError("Choose whether idle training is enabled and a threshold from 5 to 64")
        self.backend.profile(model)
        if enabled and not self.backend.model_available(model):
            raise ValueError("Choose an installed model for idle training")
        options = {"enabled": enabled, "minimum_new_examples": minimum_new_examples, "model": model}
        with self.db.connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO app_settings (name,value) VALUES (?,?)",
                (IDLE_PREFERENCE, json.dumps(options)),
            )
        with self.lock:
            if (
                self.job
                and self.job.get("idle")
                and not self.job.get("plan")
                and self.job["state"] == "running"
                and (not enabled or self.job["model"] != model)
            ):
                self.cancel.set()
        self.touch()
        return options

    def _run(self, action, work, **fields):
        with self.lock:
            if self.stop.is_set():
                raise ValueError("JARVIS is shutting down")
            if self.worker and self.worker.is_alive():
                raise ValueError("A Learning job is running")
            if self.app.active is not None or self.app.loading is not None:
                raise ValueError("Finish or stop the current chat or model load first")
            if fields.get("idle") and time.monotonic() - self.last_active < IDLE_DELAY:
                raise ValueError("JARVIS is active")
            self.cancel = threading.Event()
            self.job = {"action": action, "state": "running", **fields}

            def report(**updates):
                with self.lock:
                    # A stop can arrive after the last inference check but before
                    # publication. Serialize that decision with cancel_current().
                    if (
                        action in ("qwen-style-check", "qwen-blind-draft")
                        and updates.get("state") == "complete"
                        and self.cancel.is_set()
                    ):
                        updates = {"state": "cancelled"}
                    self.job = {**self.job, **updates}

            def run():
                try:
                    result = work(self.cancel, lambda progress: report(progress=progress))
                    report(state="complete", result=result)
                except (Cancelled, InterruptedError):
                    report(state="cancelled")
                except (ValueError, RuntimeError) as exc:
                    if self.cancel.is_set():
                        report(state="cancelled")
                    else:
                        report(state="error", error=str(exc)[:500])
                except Exception:
                    if self.cancel.is_set():
                        report(state="cancelled")
                    else:
                        report(
                            state="error", error="Learning job failed. Check the local model lab."
                        )
                finally:
                    self.touch()

            self.worker = threading.Thread(target=run, daemon=True, name="jarvis-learning-job")
            self.worker.start()
            return dict(self.job)

    def train(self, digest, *, model=DEFAULT_TRAINING_MODEL, idle=False):
        if not isinstance(digest, str) or len(digest) != 64:
            raise ValueError("Review the current dataset before training")
        self.backend.profile(model)
        if not self.backend.model_available(model):
            raise ValueError("The selected training model is unavailable")
        return self._run(
            "train",
            lambda cancel, progress: self.backend.train(
                digest, model=model, cancel=cancel, progress=progress
            ),
            digest=digest,
            model=model,
            idle=idle,
        )

    def qwen_trial(self, digest, model, *, question=None):
        if not isinstance(model, str) or model not in qwen4.CHECKPOINTS:
            raise ValueError("Select a valid Qwen 4 checkpoint")
        if not isinstance(digest, str) or len(digest) != 64:
            raise ValueError("Review the current Qwen 4 dataset")
        if not qwen4_trial.installed(model):
            raise ValueError("The local Qwen 4 training lab or checkpoint is unavailable")
        if question is not None:
            if (
                not isinstance(question, str)
                or not 1 <= len(question.strip()) <= 400
                or len(question) > 400
                or "<|" in question
                or "\x00" in question
            ):
                raise ValueError("Choose a comparison prompt of 1 to 400 characters")
            return self._run(
                "compare",
                lambda cancel, progress: qwen4_compare.compare_reviewed(
                    self.backend, model, digest, question, cancel, progress
                ),
                model=model,
                digest=digest,
            )
        qwen4_trial.prepare(self.backend, model, "reviewed", digest, for_training=True)
        return self._run(
            "qwen-trial",
            lambda cancel, progress: qwen4_trial.run(
                self.backend, model, "reviewed", digest, cancel=cancel, progress=progress
            ),
            model=model,
            digest=digest,
        )

    def compare(self, question, adapter):
        if not isinstance(question, str) or not 1 <= len(question.strip()) <= 1000:
            raise ValueError("Enter a comparison question of up to 1,000 characters")
        if not isinstance(adapter, str) or not adapter:
            raise ValueError("Choose a trained adapter")

        model = self.backend.adapter_model(adapter)

        def work(cancel, progress):
            progress({"stage": "Running original model", "done": 0, "total": 2})
            base = self.backend.ask(question, base=True, model=model, cancel=cancel)
            if cancel.is_set():
                raise Cancelled("Comparison stopped")
            progress({"stage": "Running adapter", "done": 1, "total": 2})
            adapted = self.backend.ask(question, adapter, cancel=cancel)
            return {"base": base, "adapter": adapted}

        return self._run("compare", work, model=model)

    def ask(self, question):
        if not isinstance(question, str) or not 1 <= len(question.strip()) <= 1000:
            raise ValueError("Enter a question of up to 1,000 characters")
        if not self.backend.status()["active"]:
            raise ValueError("Activate an adapter first")
        return self._run("ask", lambda cancel, progress: self.backend.ask(question, cancel=cancel))

    def cancel_current(self):
        with self.lock:
            if self.job and self.job["state"] == "running":
                self.cancel.set()

    def yield_to_chat(self):
        self.touch()
        with self.lock:
            worker = self.worker
            job = self.job
            if not worker or not worker.is_alive() or not job:
                return
            if job["state"] == "running" and not job.get("idle"):
                raise ValueError("A Learning job is running. Stop it in Learning or wait for it.")
            if job.get("idle"):
                self.cancel.set()
        worker.join(timeout=3)
        if worker.is_alive():
            raise ValueError("Idle training is stopping. Send your message again in a moment.")

    def maybe_train(self):
        options = self.preferences()
        if (
            self.app.active is not None
            or self.app.loading is not None
            or time.monotonic() - self.last_active < IDLE_DELAY
            or self.worker
            and self.worker.is_alive()
            or self.app.imports.progress
        ):
            return
        if any(job["status"] in {"running", "queued"} for job in self.app.background.list()):
            return
        if self.plans.start_ready() or not options["enabled"]:
            return
        model = options["model"]
        preview = self.backend.preview(model)
        threshold = options["minimum_new_examples"]
        if not preview["available"] or preview["count"] < threshold:
            return
        runs = [
            run
            for run in self.backend.status()["runs"]
            if run.get("model", DEFAULT_TRAINING_MODEL) == model
        ]
        if any(run.get("digest") == preview["digest"] for run in runs):
            return
        last_report = next((run["report"] for run in runs if run.get("report")), None)
        if last_report is None:
            return
        previous_ids = set(last_report.get("training_message_ids", [])) | set(
            last_report.get("heldout_message_ids", [])
        )
        if sum(pair["id"] not in previous_ids for pair in preview["pairs"]) >= threshold:
            self.train(preview["digest"], model=model, idle=True)

    def start(self):
        def run():
            while not self.stop.wait(60):
                try:
                    self.maybe_train()
                except Exception:
                    # Optional idle jobs can be tried again when another process leaves.
                    self.touch()

        self.scheduler = threading.Thread(target=run, daemon=True, name="jarvis-learning-idle")
        self.scheduler.start()

    def close(self):
        self.stop.set()
        self.cancel_current()
        if self.scheduler:
            self.scheduler.join(timeout=2)
        if self.worker:
            self.worker.join(timeout=5)


def route(handler, method, path):
    if not path.startswith("/api/learning/") or path == "/api/learning/feedback":
        return False
    jobs = handler.server.app.learning
    dataset = jobs.dataset
    action = path.removeprefix("/api/learning/")
    query = parse_qs(urlsplit(handler.path).query, keep_blank_values=True)
    if method == "GET" and action == "state":
        handler._keys(query, set(), set())
        result = {**jobs.backend.status(), "job": jobs.job, "idle": jobs.preferences()}
        for model, name in (
            (qwen4.MODEL, "Qwen 4 35B A3B · GGUF"),
            (qwen4.ABLITERATED_MODEL, "Qwen 4 35B A3B · Less restrictive · SC117 GGUF"),
        ):
            checkpoint = qwen4.CHECKPOINTS[model]
            trial = qwen4_trial.installed(model)
            result["models"].append(
                {
                    "id": model,
                    "name": name,
                    "base": checkpoint.source,
                    "revision": checkpoint.revision,
                    "available": False,
                    "trainable": False,
                    "dataset_export": True,
                    "trial": trial,
                    "reason": (
                        "Review the examples before starting a separate Qwen 4 trial. "
                        "You choose when to use a trained adapter in personal chat."
                        if trial
                        else "You can export reviewed examples for this checkpoint. "
                        "Its experimental GGUF trainer is separate and requires the local model lab."
                    ),
                }
            )
        preferred = QWEN_POLICIES.get(read_policy(jobs.db))
        if preferred:
            result["preferred_model"] = preferred
    elif method == "GET" and action in ("qwen-plan", "qwen-adapters"):
        handler._keys(query, {"model"}, {"model"})
        if len(query["model"]) != 1:
            raise ValueError("Select one checkpoint")
        model = query["model"][0]
        validate_model(model)
        result = (
            jobs.plans.status(model)
            if action == "qwen-plan"
            else qwen4_adapters.status(jobs.backend, model)
        )
    elif method == "GET" and action == "new-conversations":
        handler._keys(query, {"platform", "model", "cursor"}, {"platform"})
        if any(len(v) != 1 for v in query.values()):
            raise ValueError("Use each discovery filter once")
        result = new_conversations(dataset, **{k: v[0] for k, v in query.items()})
    elif method == "POST" and action in {
        "qwen-plan",
        "qwen-disable",
        "qwen-activate",
        "qwen-rollback",
        "qwen-evaluate",
        "qwen-style-check",
        "qwen-blind-draft",
    }:
        handler._keys(query, set(), set())
        body = handler._body()
        required = {
            "qwen-plan": {"model", "trigger", "digest", "ids"},
            "qwen-disable": {"model"},
            "qwen-activate": {"model", "adapter_id"},
            "qwen-rollback": {"model"},
            "qwen-evaluate": {"model", "adapter_id"},
            "qwen-style-check": {"model", "adapter_id"},
            "qwen-blind-draft": {"model", "adapter_id", "question"},
        }[action]
        optional = {"owner_checks"} if action == "qwen-plan" else set()
        handler._keys(body, required | optional, required)
        model = body["model"]
        validate_model(model)
        jobs.touch()
        if action == "qwen-plan":
            result = jobs.plans.configure(**body)
        elif action == "qwen-disable":
            result = jobs.plans.disable(model)
        elif action in ("qwen-evaluate", "qwen-style-check", "qwen-blind-draft"):
            ident = body["adapter_id"]
            if not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{64}", ident):
                raise ValueError("Choose an adapter to evaluate")
            evaluate = {
                "qwen-evaluate": qwen4_adapters.evaluate,
                "qwen-style-check": qwen4_style_check.evaluate,
                "qwen-blind-draft": qwen4_style_check.blind_draft,
            }[action]
            extra = {}
            if action == "qwen-blind-draft":
                qwen4_style_check.validate_task(body["question"])
                extra["question"] = body["question"]
            result = jobs._run(
                action,
                lambda cancel, progress: evaluate(
                    jobs.backend, model, ident, cancel, progress, **extra
                ),
                model=model,
                adapter_id=ident,
            )
        else:
            if (
                jobs.app.active is not None
                or jobs.app.loading is not None
                or (jobs.job or {}).get("state") == "running"
            ):
                raise ValueError(
                    "Finish the current chat or Learning job before switching adapters"
                )
            result = (
                qwen4_adapters.activate(jobs.backend, model, body["adapter_id"])
                if action == "qwen-activate"
                else qwen4_adapters.rollback(jobs.backend, model)
            )
    elif method == "GET" and action == "accounts":
        handler._keys(query, set(), set())
        with jobs.db.connect() as connection:
            imports = [
                dict(row)
                for row in connection.execute(
                    "SELECT id,filename FROM imports WHERE status IN ('complete','partial') "
                    "ORDER BY updated_at DESC,id LIMIT 200"
                )
            ]
        result = {
            **dataset.accounts(),
            "imports": imports,
            "projects": [
                {"id": item["id"], "name": item["name"]} for item in ProjectService(jobs.db).list()
            ],
        }
    elif method == "GET" and action == "writing-style":
        handler._keys(query, set(), set())
        result = writing_style.profile(jobs.db)
    elif method == "GET" and action == "coverage":
        handler._keys(query, set(), set())
        result = coverage(jobs.db)
    elif method == "GET" and action == "recall":
        handler._keys(query, {"platform", "cursor", "model"}, {"platform"})
        if any(len(v) != 1 for v in query.values()):
            raise ValueError("Use each recall filter once")
        model = query.get("model", [None])[0]
        if model is not None and model not in qwen4.CHECKPOINTS:
            raise ValueError("Choose a supported Qwen 4 checkpoint")
        result = learning_recall.drafts(
            dataset, query["platform"][0], query.get("cursor", [None])[0]
        )
        if model and result["candidates"]:
            fit = qwen4_dataset.trial_fit(model, result["candidates"], [])
            if fit:
                result["token_limit"] = fit["limit"]
                for pair, n in zip(result["candidates"], fit["lengths"], strict=True):
                    pair["tokens"] = n
    elif method == "GET" and action == "instagram-sample":
        handler._keys(query, set(), set())
        result = instagram_sample(dataset)
    elif method == "POST" and action == "approve-batch":
        handler._keys(query, set(), set())
        body = handler._body()
        handler._keys(body, {"items"}, {"items"})
        jobs.touch()
        result = approve_batch(dataset, body["items"])
    elif method == "GET" and action == "preview":
        handler._keys(query, {"model"}, set())
        models = query.get("model", [DEFAULT_TRAINING_MODEL])
        if len(models) != 1:
            raise ValueError("Choose one training model")
        result = (
            qwen4_dataset.preview(jobs.backend, models[0])
            if models[0] in qwen4.CHECKPOINTS
            else jobs.backend.preview(models[0])
        )
        if models[0] in qwen4.CHECKPOINTS and result["count"]:
            # The UI can preview the exact split of any subset locally. The
            # server recomputes it independently when the user saves the plan.
            result["group_order"] = sorted({p["group"] for p in result["pairs"]}, key=fingerprint)
            result["saved_selection"] = jobs.plans.selection(models[0], result["pairs"])
            with jobs.db.connect() as db:
                result["reply_platforms"] = qwen4_dataset.reply_platforms(db, result["pairs"])
            result["comparison_keys"] = qwen4_dataset.comparison_keys(result["pairs"])
            result["trial_fit"] = qwen4_dataset.trial_fit(
                models[0], result["pairs"], result["holdout_groups"]
            )
            result["latest_trial"] = qwen4_trial.latest(
                models[0], result["digest"], learner=jobs.backend
            )
    elif method == "GET" and action in {"candidates", "reviewed"}:
        fields = {"cursor", "limit"}
        if action == "candidates":
            fields |= {"platform", "author", "thread_id", "import_id", "project_id"}
        handler._keys(query, fields, set())
        if any(len(v) != 1 for v in query.values()):
            raise ValueError("Use each dataset filter once")
        params = {k: v[0] for k, v in query.items()}
        limit, cursor = int(params.pop("limit", 12)), params.pop("cursor", None)
        if action == "candidates":
            result = dataset.candidates(params, limit=limit, cursor=cursor)
        else:
            result = dataset.reviewed(limit=limit, cursor=cursor)
    elif method == "POST" and action in {
        "style",
        "grounded",
        "grounded-review",
        "recall-review",
        "remove",
        "train",
        "qwen-trial",
        "qwen-compare",
        "export-qwen4",
        "compare",
        "ask",
        "stop",
        "activate",
        "rollback",
        "idle",
    }:
        handler._keys(query, set(), set())
        body = handler._body()
        grounded = {"record_id", "quote", "question", "answer"}
        keys = {
            "style": {"record_id", "revision", "decision", "filters"},
            "grounded": grounded,
            "grounded-review": grounded | {"revision", "decision"},
            "recall-review": {"items", "decision"},
            "remove": {"id", "revision"},
            "train": {"digest"},
            "qwen-trial": {"digest", "model"},
            "qwen-compare": {"digest", "model", "question"},
            "export-qwen4": {"digest"},
            "compare": {"question", "adapter"},
            "ask": {"question"},
            "stop": set(),
            "activate": {"id"},
            "rollback": set(),
            "idle": {"enabled", "minimum_new_examples"},
        }[action]
        extras = {"model"} if action in {"train", "idle", "export-qwen4"} else set()
        handler._keys(body, keys | extras, keys)
        jobs.touch()
        if action == "style":
            result = dataset.review_style(**body)
        elif action == "grounded":
            result = dataset.grounded(**body)
        elif action == "grounded-review":
            result = dataset.review_grounded(**body)
        elif action == "recall-review":
            result = learning_recall.decide(dataset, **body)
        elif action == "remove":
            result = dataset.remove(**body)
        elif action == "train":
            result = jobs.train(**body)
        elif action in ("qwen-trial", "qwen-compare"):
            if action == "qwen-compare" and not isinstance(body["question"], str):
                raise ValueError("Enter a comparison prompt")
            result = jobs.qwen_trial(**body)
        elif action == "export-qwen4":
            result = (
                qwen4_dataset.export(jobs.backend, **body)
                if "model" in body
                else qwen4_dataset.export_by_digest(jobs.backend, body["digest"])
            )
        elif action == "compare":
            result = jobs.compare(**body)
        elif action == "ask":
            result = jobs.ask(**body)
        elif action == "activate":
            result = jobs.backend.activate(body["id"])
        elif action == "rollback":
            result = jobs.backend.rollback()
        elif action == "idle":
            result = jobs.set_preferences(**body)
        else:
            jobs.cancel_current()
            result = {"ok": True}
    else:
        handler._json({"error": "Not found"}, 404)
        return True
    handler._json(
        result,
        202
        if action
        in {
            "train",
            "qwen-trial",
            "qwen-compare",
            "qwen-evaluate",
            "qwen-style-check",
            "qwen-blind-draft",
            "compare",
            "ask",
        }
        else 200,
    )
    return True
