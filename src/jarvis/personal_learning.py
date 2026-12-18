"""Local personal adapter selection, training, and version management."""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from itertools import zip_longest
from pathlib import Path

from .database import utc_now
from .learning_dataset import SENSITIVE, LearningDataset
from .personal_runner import MAX_PAIRS
from .streaming import Cancelled
from .training_models import DEFAULT_TRAINING_MODEL, TRAINING_MODELS, training_model_installed
from .warm_runner import release_idle

MAX_QUESTION = 1000
MAX_ANSWER = 800
MAX_RUNTIME = 900
ADAPTER_FILES = ("adapter_config.json", "adapter_model.safetensors")
ACTIVE_SETTING = "personal_adapter_selection"


def fingerprint(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def usable_text(value, limit):
    return (
        isinstance(value, str)
        and 1 <= len(value.strip()) <= limit
        and "<|" not in value
        and "\0" not in value
        and not any(0xD800 <= ord(char) <= 0xDFFF for char in value)
    )


def _activation_block(report):
    """Keep unscored single-group trials distinguishable from failed comparisons."""
    before = report.get("heldout_loss_before")
    after = report.get("heldout_loss_after")
    if before is None and after is None and not report.get("heldout_message_ids"):
        return None
    if any(
        type(value) not in (int, float) or value < 0 or not math.isfinite(value)
        for value in (before, after)
    ):
        raise ValueError("Invalid held-out loss")
    if after > before:
        return "Held-out loss increased. Keep the base model and review the training examples."
    return None


class PersonalLearning:
    def __init__(self, settings, db):
        self.settings = settings
        self.db = db
        self.root = settings.home / "personal-adapters"
        self.lab = (
            Path(os.environ.get("JARVIS_MODEL_LAB_HOME", "~/.local/share/jarvis-model-lab"))
            .expanduser()
            .resolve()
        )
        self.python = self.lab / "venv/bin/python"
        self.worker = Path(__file__).with_name("personal_runner.py").resolve()

    @staticmethod
    def profile(model):
        if not isinstance(model, str) or model not in TRAINING_MODELS:
            raise ValueError("Choose a supported training model in Learning")
        return TRAINING_MODELS[model]

    @property
    def available(self):
        return training_model_installed(self.profile(DEFAULT_TRAINING_MODEL), self.lab)

    def model_available(self, model):
        profile = self.profile(model)
        if model == DEFAULT_TRAINING_MODEL:
            return self.available
        return training_model_installed(profile, self.lab)

    def models(self):
        return [
            {
                "id": model,
                "name": profile.name,
                "base": profile.base,
                "revision": profile.revision,
                "available": self.model_available(model),
            }
            for model, profile in TRAINING_MODELS.items()
        ]

    def adapter_model(self, adapter):
        return self._manifest(adapter)["model"]

    def _chat(self, c, ids=None):
        query = """
            SELECT a.id, a.conversation_id, u.content AS question, a.content AS answer
            FROM messages a JOIN turns t ON t.id=a.turn_id AND t.conversation_id=a.conversation_id
            JOIN messages u ON u.turn_id=t.id AND u.conversation_id=t.conversation_id
            WHERE a.role='assistant' AND u.role='user' AND u.id<a.id
            AND length(u.content)<=? AND length(a.content)<=?
            AND json_extract(a.metadata,'$.rating')='good'
            AND coalesce(json_extract(a.metadata,'$.partial'),0)=0
            AND coalesce(json_array_length(a.metadata,'$.tool_calls'),0)=0
            AND t.status='complete' AND coalesce(json_array_length(t.sources),-1)=0
            AND coalesce(json_extract(t.route,'$.response_mode'),'')=''
            AND NOT EXISTS (SELECT 1 FROM conversation_projects p WHERE p.conversation_id=a.conversation_id)
            AND (SELECT count(*) FROM messages m WHERE m.turn_id=t.id)=2
        """
        params = [MAX_QUESTION, MAX_ANSWER]
        if ids is not None:
            if not ids:
                return []
            query += " AND a.id IN (" + ",".join("?" for _ in ids) + ")"
            params.extend(ids)
        query += " ORDER BY a.id DESC LIMIT ?"
        params.append(MAX_PAIRS * 4)
        return [
            {
                "id": f"chat:{row['id']}",
                "group": f"conversation:{row['conversation_id']}",
                "question": row["question"],
                "answer": row["answer"],
            }
            for row in c.execute(query, params)
        ]

    def _source(self, c, ids=None):
        if ids is not None and not ids:
            return []
        return LearningDataset(self.db).training_pairs(limit=MAX_PAIRS, ids=ids, connection=c)

    @staticmethod
    def _usable_pairs(pairs):
        for pair in pairs:
            if pair is None:
                continue
            question = pair["question"].strip()
            answer = pair["answer"].strip()
            if (
                usable_text(question, MAX_QUESTION)
                and usable_text(answer, MAX_ANSWER)
                and not SENSITIVE.search(question)
                and not SENSITIVE.search(answer)
            ):
                yield {
                    "id": pair["id"],
                    "group": pair["group"],
                    "question": question,
                    "answer": answer,
                }

    def preview(self, model=DEFAULT_TRAINING_MODEL):
        profile = self.profile(model)
        # The preview and worker input derive from one consistent read snapshot.
        with self.db.connect() as c:
            c.execute("BEGIN")
            chat = self._chat(c)
            source = self._source(c)
            good_chat = c.execute(
                "SELECT count(*) FROM messages WHERE role='assistant' AND json_extract(metadata,'$.rating')='good'"
            ).fetchone()[0]
        counts = {"chat": 0, "source": 0}
        pairs = []
        seen = set()
        for chat_pair, source_pair in zip_longest(chat, source):
            for kind, row in (("chat", chat_pair), ("source", source_pair)):
                for pair in self._usable_pairs([row]):
                    contents = (pair["question"], pair["answer"])
                    if contents not in seen and len(pairs) < MAX_PAIRS:
                        pairs.append(pair)
                        seen.add(contents)
                        counts[kind] += 1
            if len(pairs) == MAX_PAIRS:
                break
        return {
            "pairs": pairs,
            "count": len(pairs),
            "counts": counts,
            "good_rated_chat_outside_preview": good_chat - counts["chat"],
            "model": model,
            "digest": fingerprint({"model": model, "revision": profile.revision, "pairs": pairs}),
            "available": self.model_available(model),
        }

    @contextmanager
    def _model_lock(self, *, evict=True):
        with open(str(self.db.path) + ".agent.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("A local model is busy. Try again when it finishes.") from exc
            if evict:
                release_idle(self.db.path)
            yield lock.fileno()

    def _run(self, action, request, directory, fd, *, cancel=None, progress=None):
        model = request["model"]
        if not self.model_available(model):
            raise ValueError(f"{self.profile(model).name} training files are unavailable")
        if cancel is not None and cancel.is_set():
            raise Cancelled("Learning stopped")
        env = {
            "HOME": str(Path.home()),
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "JARVIS_MODEL_LAB_HOME": str(self.lab),
            "HF_HUB_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "TOKENIZERS_PARALLELISM": "false",
        }
        if "CUDA_VISIBLE_DEVICES" in os.environ:
            env["CUDA_VISIBLE_DEVICES"] = os.environ["CUDA_VISIBLE_DEVICES"]
        argv = [
            "/usr/bin/setpriv",
            "--pdeathsig",
            "KILL",
            "--",
            str(self.python),
            "-I",
            str(self.worker),
            action,
            str(directory) if directory else "",
            str(fd),
        ]
        # Local, unnamed streams keep prompts out of the process list and avoid pipe backpressure.
        with tempfile.TemporaryFile() as inputs, tempfile.TemporaryFile() as outputs:
            encoded = json.dumps(request, ensure_ascii=False).encode("utf-8")
            if len(encoded) > 2_000_000:
                raise ValueError("Dataset exceeds the local trainer request limit")
            inputs.write(encoded)
            inputs.seek(0)
            deadline = time.monotonic() + MAX_RUNTIME
            process = subprocess.Popen(
                argv,
                stdin=inputs,
                stdout=outputs,
                stderr=subprocess.DEVNULL,
                env=env,
                cwd=self.lab,
                pass_fds=(fd,),
                umask=0o077,
            )
            offset = 0
            pending = b""
            result = None
            error = None
            try:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled("Learning stopped")
                    if time.monotonic() > deadline:
                        raise RuntimeError("Local learning exceeded its 15 minute limit")
                    status = process.poll()
                    chunk = os.pread(outputs.fileno(), 262144 - offset, offset)
                    offset += len(chunk)
                    if offset >= 262144:
                        raise RuntimeError("The trainer emitted an oversized response")
                    data = (pending + chunk).split(b"\n")
                    pending = data.pop()
                    for line in data:
                        try:
                            event = json.loads(line)
                        except (ValueError, UnicodeError):
                            continue
                        if not isinstance(event, dict):
                            continue
                        if "result" in event:
                            result = event["result"]
                        elif "error" in event:
                            error = str(event["error"])[:256]
                        elif progress is not None and "stage" in event:
                            progress(event)
                    if status is not None:
                        if status or not isinstance(result, dict):
                            raise RuntimeError(error or "The local model worker failed")
                        return result
                    time.sleep(0.1)
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()

    def train(self, digest, *, model=DEFAULT_TRAINING_MODEL, cancel=None, progress=None):
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Preview the selected dataset before training")
        profile = self.profile(model)
        with self._model_lock() as fd:
            selection = self.preview(model)
            if selection["digest"] != digest:
                raise ValueError("The model or approved examples changed. Review a fresh preview.")
            if not selection["count"]:
                raise ValueError("Approve at least one eligible example before training")
            if progress:
                progress({"stage": "preparing"})
            self.root.mkdir(mode=0o700, exist_ok=True)
            if self.root.is_symlink():
                raise ValueError("Personal adapters require a local directory")
            run_id = uuid.uuid4().hex
            # Publish the candidate only after verifying the worker completed and flushed its artifacts.
            with tempfile.TemporaryDirectory(prefix=".training-", dir=self.root) as work:
                staging = Path(work) / run_id
                staging.mkdir(mode=0o700)
                report = self._run(
                    "train",
                    {"pairs": selection["pairs"], "model": model},
                    staging,
                    fd,
                    cancel=cancel,
                    progress=progress,
                )
                if not self._matches_profile(report, profile):
                    raise ValueError("The training worker returned a different model")
                used_ids = set(report["training_message_ids"]) | set(report["heldout_message_ids"])
                examples = [
                    {"id": pair["id"], "group": pair["group"], "sha256": fingerprint(pair)}
                    for pair in selection["pairs"]
                    if pair["id"] in used_ids
                ]
                manifest = {
                    "id": run_id,
                    "state": "candidate",
                    "activation_block": _activation_block(report),
                    "model": model,
                    "created_at": utc_now(),
                    "digest": digest,
                    "counts": selection["counts"],
                    "examples": examples,
                    "report": report,
                }
                self._verify_files(staging, report)
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                with os.fdopen(os.open(staging / "manifest.json", flags, 0o600), "w") as dest:
                    json.dump(manifest, dest, ensure_ascii=False, allow_nan=False)
                    dest.flush()
                    os.fsync(dest.fileno())
                _sync(staging)
                if cancel is not None and cancel.is_set():
                    raise Cancelled("Learning stopped")
                staging.rename(self.root / run_id)
                _sync(self.root)
            return manifest

    def _directory(self, run_id):
        if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ValueError("Choose a local adapter")
        path = self.root / run_id
        if self.root.is_symlink() or path.is_symlink() or not path.is_dir():
            raise ValueError("Local adapter not found")
        return path

    def _manifest(self, run_id):
        path = self._directory(run_id) / "manifest.json"
        try:
            with open(path, "rb", opener=_noopener) as file:
                record = json.loads(file.read(131073))
            if not isinstance(record, dict):
                raise ValueError
            model = record.get("model", DEFAULT_TRAINING_MODEL)
            if record["id"] != run_id or not self._matches_profile(
                record["report"], self.profile(model)
            ):
                raise ValueError
            return {
                **record,
                "model": model,
                "activation_block": _activation_block(record["report"]),
            }
        except (ValueError, OSError, KeyError, TypeError, OverflowError):
            raise ValueError("Invalid local adapter metadata") from None

    @staticmethod
    def _matches_profile(report, profile):
        return (
            isinstance(report, dict)
            and report.get("base") == profile.base
            and report.get("revision") == profile.revision
            and report.get("format") == 1
        )

    @staticmethod
    def _verify_files(directory, report):
        try:
            for name in ADAPTER_FILES:
                with open(directory / name, "rb", opener=_noopener) as file:
                    size = os.fstat(file.fileno()).st_size
                    if not 0 < size <= 32 * 1024**2:
                        raise ValueError
                    if hashlib.file_digest(file, "sha256").hexdigest() != report["files"][name]:
                        raise ValueError
        except (OSError, ValueError, KeyError, TypeError):
            raise ValueError("The local adapter did not pass its integrity check") from None

    def _validate_examples(self, c, run):
        allowed = {row["id"]: row["sha256"] for row in run["examples"]}
        chat_ids = [int(item[5:]) for item in allowed if item.startswith("chat:")]
        source_ids = [item for item in allowed if not item.startswith("chat:")]
        rows = self._chat(c, chat_ids) + self._source(c, source_ids)
        current = {pair["id"]: fingerprint(pair) for pair in self._usable_pairs(rows)}
        if not allowed or any(
            current.get(item_id) != sha256 for item_id, sha256 in allowed.items()
        ):
            raise ValueError(
                "Some examples for this adapter changed or were withdrawn. Retrain on current examples."
            )

    @staticmethod
    def _selection(c):
        row = c.execute("SELECT value FROM app_settings WHERE name=?", (ACTIVE_SETTING,)).fetchone()
        return json.loads(row[0]) if row else {"active": None, "previous": None}

    @staticmethod
    def _save_selection(c, active, previous):
        settings = {"active": active, "previous": previous}
        c.execute(
            "INSERT OR REPLACE INTO app_settings(name,value) VALUES(?,?)",
            (ACTIVE_SETTING, json.dumps(settings)),
        )
        return settings

    def status(self):
        with self.db.connect() as c:
            selection = self._selection(c)
        runs = []
        if self.root.is_dir() and not self.root.is_symlink():
            directories = sorted(
                (path for path in self.root.iterdir() if re.fullmatch(r"[0-9a-f]{32}", path.name)),
                key=lambda path: path.lstat().st_mtime_ns,
                reverse=True,
            )
            for path in directories[:100]:
                try:
                    runs.append(self._manifest(path.name))
                except ValueError:
                    continue
        blocked = False
        if selection["active"]:
            try:
                blocked = bool(self._manifest(selection["active"])["activation_block"])
            except ValueError:
                blocked = True
            if blocked:
                selection["active"] = None
        return {
            "available": self.available,
            "models": self.models(),
            "runs": runs,
            "blocked": blocked,
            **selection,
        }

    def activate(self, run_id):
        run = self._manifest(run_id)
        if run["activation_block"]:
            raise ValueError("Activation blocked. " + run["activation_block"])
        self._verify_files(self._directory(run_id), run["report"])
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            self._validate_examples(c, run)
            selected = self._selection(c)
            if selected["active"] == run_id:
                return selected
            return self._save_selection(c, run_id, selected["active"])

    def rollback(self):
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            selected = self._selection(c)
            previous = selected["previous"]
            if previous is not None:
                run = self._manifest(previous)
                if run["activation_block"]:
                    return self._save_selection(c, None, selected["active"])
                self._verify_files(self._directory(previous), run["report"])
                self._validate_examples(c, run)
            return self._save_selection(c, previous, selected["active"])

    def ask(self, question, id=None, *, base=False, model=None, cancel=None):
        if not usable_text(question, MAX_QUESTION):
            raise ValueError("Enter a question with 1 to 1,000 characters")
        with self._model_lock() as fd:
            directory = None
            if base and id is not None or not base and model is not None:
                raise ValueError("Choose a base model or an adapter")
            if base:
                model = DEFAULT_TRAINING_MODEL if model is None else model
                self.profile(model)
            else:
                with self.db.connect() as c:
                    c.execute("BEGIN")
                    run_id = id if id is not None else self._selection(c)["active"]
                    if not run_id:
                        raise ValueError("Select an adapter or choose the base model")
                    run = self._manifest(run_id)
                    if id is None and run["activation_block"]:
                        raise ValueError("Activation blocked. " + run["activation_block"])
                    self._validate_examples(c, run)
                model = run["model"]
                directory = self._directory(run_id)
                self._verify_files(directory, run["report"])
            return self._run(
                "ask", {"question": question.strip(), "model": model}, directory, fd, cancel=cancel
            )


def _noopener(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def _sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
