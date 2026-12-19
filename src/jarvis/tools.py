from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Any

from .archive_coverage import inspect as archive_coverage
from .database import Database
from .inbox_organizer import digest_arg
from .retrieval import Retriever
from .sandbox import CommandSandbox
from .workspace import Workspace

ApprovalCallback = Callable[[str, dict[str, Any]], bool]


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    parameters: dict[str, Any]
    requires_approval: bool = False

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {**self.parameters, "additionalProperties": False},
            },
        }


SEARCH_FILTERS = {
    "platform": "Platform such as instagram, chatgpt or github",
    "author": "Exact indexed sender label, including punctuation and emoji",
    "thread_id": "Exact indexed conversation ID from a source result",
    "repository": "Exact indexed repository name",
    "from_date": "First date to include, YYYY-MM-DD",
    "to_date": "Last date to include, YYYY-MM-DD",
}


TOOL_DEFINITIONS = [
    ToolDefinition(
        "list_files",
        "List files within the configured JARVIS workspace.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path; defaults to ."},
                "recursive": {"type": "boolean"},
                "max_entries": {"type": "integer", "minimum": 1, "maximum": 500},
            },
        },
    ),
    ToolDefinition(
        "read_file",
        "Read a UTF-8 text file within the configured JARVIS workspace.",
        {
            "type": "object",
            "required": ["path"],
            "properties": {
                "path": {"type": "string"},
                "max_chars": {"type": "integer", "minimum": 1, "maximum": 50000},
            },
        },
    ),
    ToolDefinition(
        "search_knowledge",
        "Search indexed local records and return provenance, sender attribution and nearby conversation context. Optional filters narrow the primary matches.",
        {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "owner_only": {
                    "type": "boolean",
                    "description": "Search the user's own indexed messages by text, excluding unconfirmed senders and nearby replies.",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 10},
                **{
                    key: {"type": "string", "description": label}
                    for key, label in SEARCH_FILTERS.items()
                },
            },
        },
    ),
    ToolDefinition(
        "remember",
        "Store or update one explicit long-term fact at the user's request. Requires approval.",
        {
            "type": "object",
            "required": ["key", "value"],
            "properties": {
                "key": {"type": "string"},
                "value": {"type": "string"},
            },
        },
        requires_approval=True,
    ),
    ToolDefinition(
        "current_time",
        "Get the computer's current local time.",
        {"type": "object", "properties": {}},
    ),
    ToolDefinition(
        "write_file",
        "Write a UTF-8 text file inside the workspace. Requires user approval.",
        {
            "type": "object",
            "required": ["path", "content"],
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "overwrite": {"type": "boolean"},
            },
        },
        requires_approval=True,
    ),
    ToolDefinition(
        "run_command",
        "Run an allowlisted command in an isolated disposable workspace copy with no network. Changes are discarded. Requires approval.",
        {
            "type": "object",
            "required": ["argv"],
            "properties": {
                "argv": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 30,
                },
                "cwd": {"type": "string", "description": "Relative working directory"},
            },
        },
        requires_approval=True,
    ),
]

_PATH = {"type": "string", "description": "Relative path inside the private local inbox"}
_DIGEST = {"type": "string", "description": "Exact SHA-256 returned by inbox_preview"}
_PAGE = {
    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
    "offset": {"type": "integer", "minimum": 0, "maximum": 1000000},
}
PERSONAL_TOOL_PREFIXES = ("inbox_", "learning_")


def inbox_tool(name, description, properties, required=(), approval=False):
    return ToolDefinition(
        name,
        description,
        {"type": "object", "properties": properties, "required": list(required)},
        approval,
    )


INBOX_TOOLS = [
    inbox_tool(
        "inbox_list",
        "Discover inbox files and directories one level at a time. Pass a directory path to open it, or omit path for the root.",
        {"path": _PATH, **_PAGE},
    ),
    inbox_tool(
        "inbox_manifest",
        "Search metadata of indexed inbox files by path, category, status or digest.",
        {"query": {"type": "string"}, **_PAGE},
    ),
    inbox_tool(
        "inbox_preview",
        "Classify one inbox file by content and inspect guarded archive headers. Returns its SHA-256, suggested destination and duplicate status.",
        {"path": _PATH},
        ["path"],
    ),
    inbox_tool(
        "inbox_archive_coverage",
        "Report the kinds of records and message authorship counts actually indexed from one inbox archive, with platform documentation links. This does not unpack or move the archive.",
        {"path": _PATH},
        ["path"],
    ),
    inbox_tool(
        "inbox_move",
        "Move one previewed inbox file to its suggested category inside Sorted. Requires approval. Returns the id for undo.",
        {"path": _PATH, "sha256": _DIGEST},
        ["path", "sha256"],
        True,
    ),
    inbox_tool(
        "inbox_ingest",
        "Index one previewed inbox file in the local knowledge library, preserving provenance. Requires approval.",
        {"path": _PATH, "sha256": _DIGEST},
        ["path", "sha256"],
        True,
    ),
    inbox_tool(
        "inbox_undo",
        "Restore one sorted inbox file to its original path by move id. Requires approval.",
        {"id": {"type": "integer", "minimum": 1, "maximum": 2**63 - 1}},
        ["id"],
        True,
    ),
    inbox_tool(
        "inbox_history",
        "List reversible inbox move ids and their state.",
        {"limit": {"type": "integer", "minimum": 1, "maximum": 100}},
    ),
]

LEARNING_TOOLS = [
    inbox_tool(
        "inbox_instagram_senders",
        "Count indexed Instagram messages, confirmed owner matches and conversations by "
        "sender coverage. Unavailable is a subset of ambiguous. Sender labels may be display "
        "names. No usernames or message text are returned.",
        {},
    ),
    inbox_tool(
        "learning_qwen4_status",
        "Check the approved Qwen 4 training dataset, its train and evaluation counts, and whether local training is available. Returns the current export digest without returning private examples.",
        {},
    ),
    inbox_tool(
        "learning_prepare_qwen4",
        "Save the exact reviewed dataset as private local JSONL for Qwen 4. Takes the dataset digest from learning_qwen4_status and requires user approval. This prepares data and does not start training.",
        {
            "digest": {
                "type": "string",
                "description": "Exact dataset digest from learning_qwen4_status",
            }
        },
        ["digest"],
        True,
    ),
]


class ToolExecutor:
    ALLOWED_COMMANDS = {"python", "python3", "pytest", "rg", "ls", "pwd", "head", "tail", "wc"}

    def __init__(
        self,
        workspace: Path,
        database: Database,
        retriever: Retriever,
        policy: str = "ask",
        *,
        inbox=None,
    ):
        self.workspace = workspace.resolve()
        self.files = Workspace(workspace)
        self.sandbox = CommandSandbox(self.files)
        self.database = database
        self.retriever = retriever
        if policy not in {"ask", "read-only"}:
            raise ValueError("Unknown tool policy")
        self.policy = policy
        self.inbox = inbox
        catalog = TOOL_DEFINITIONS + (INBOX_TOOLS + LEARNING_TOOLS if inbox else [])
        self._definitions = {definition.name: definition for definition in catalog}

    @property
    def schemas(self) -> list[dict[str, Any]]:
        return [
            definition.schema()
            for definition in self._definitions.values()
            if self.policy != "read-only" or not definition.requires_approval
        ]

    def catalog_access(self):
        """Navigation hints stay separate from model-facing function schemas."""
        return {
            name: {
                "approval": definition.requires_approval,
                "personal_only": name.startswith(PERSONAL_TOOL_PREFIXES),
            }
            for name, definition in self._definitions.items()
            if self.policy != "read-only" or not definition.requires_approval
        }

    def requested_read_tool(self, prompt, allowed):
        match = re.match(r"\s*(?:please\s+)?(?:use|call)\s+`?([a-z_][a-z0-9_]*)\b", prompt, re.I)
        if match:
            name = match[1].lower()
            definition = self._definitions.get(name)
            if name in allowed and definition is not None and not definition.requires_approval:
                return name
        return None

    def _safe_path(self, relative: str) -> Path:
        return self.workspace / self.files.relative(relative)

    def _validate(self, definition, arguments):
        if not isinstance(arguments, dict):
            raise ValueError("Tool arguments must be an object")
        schema = definition.parameters
        properties = schema.get("properties", {})
        if set(arguments) - set(properties):
            raise ValueError("Unknown tool arguments")
        if any(key not in arguments for key in schema.get("required", [])):
            raise ValueError("Missing required tool arguments")
        for key, value in arguments.items():
            rule = properties[key]
            expected = {"string": str, "boolean": bool, "integer": int, "array": list}[rule["type"]]
            if type(value) is not expected:
                raise ValueError(f"{key} must be {rule['type']}")
            if expected is str and (
                len(value) > (1000000 if key == "content" else 4000) or "\x00" in value
            ):
                raise ValueError(f"{key} exceeds length limits or contains a NUL")
            if expected is int and not rule.get("minimum", value) <= value <= rule.get(
                "maximum", value
            ):
                raise ValueError(f"{key} is outside its allowed range")
            if expected is list and (
                not rule.get("minItems", 0) <= len(value) <= rule.get("maxItems", 30)
                or any(
                    type(item) is not str or len(item) > 4000 or "\x00" in item for item in value
                )
            ):
                raise ValueError(f"Invalid {key} list")
        if definition.name == "run_command":
            command = arguments["argv"][0]
            if Path(command).name != command:
                raise PermissionError(
                    "Command paths are not allowed; use an allowlisted command name"
                )
            if command not in self.ALLOWED_COMMANDS:
                raise PermissionError(f"Command {command!r} is not allowlisted")
        if definition.name == "remember" and (
            not arguments["key"].strip()
            or len(arguments["key"]) > 120
            or not arguments["value"].strip()
        ):
            raise ValueError("Memory needs a nonempty key (max 120 characters) and value")
        if definition.name == "learning_prepare_qwen4":
            digest_arg(arguments["digest"])

    def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        approve: ApprovalCallback,
        *,
        conversation_id=None,
        turn_id=None,
        cancel: Event | None = None,
        knowledge_filters=None,
    ) -> str:
        approved = False
        success = False
        frozen = copy.deepcopy(arguments)
        try:
            definition = self._definitions.get(name)
            if definition is None:
                raise ValueError(f"Unknown tool: {name}")
            if (
                name.startswith(PERSONAL_TOOL_PREFIXES)
                and knowledge_filters
                and knowledge_filters.get("project_id") is not None
            ):
                raise PermissionError(
                    "Personal inbox and learning tools are unavailable in a project conversation"
                )
            self._validate(definition, frozen)
            if cancel and cancel.is_set():
                raise PermissionError("Turn cancelled")
            if definition.requires_approval:
                if self.policy == "read-only":
                    raise PermissionError("Read-only policy blocks this tool")
                shown = copy.deepcopy(frozen)
                decision = approve(name, shown)
                if shown != frozen or arguments != frozen:
                    raise PermissionError("Tool arguments changed during approval")
                if decision is not True:
                    raise PermissionError("User denied this action (or approval expired)")
            approved = True
            if cancel and cancel.is_set():
                raise PermissionError("Turn cancelled")
            if name == "search_knowledge":
                filters = {key: frozen[key] for key in SEARCH_FILTERS if key in frozen}
                scope = dict(knowledge_filters or {})
                owner_only = scope.pop("owner_only", False) or frozen.get("owner_only", False)
                if scope.get("platform") and filters.get("platform") not in (
                    None,
                    "",
                    scope["platform"],
                ):
                    raise ValueError("Search platform conflicts with the requested message source")
                filters.update(scope)
                value = self.retriever.search(
                    frozen["query"],
                    frozen.get("limit", 5),
                    filters=filters or None,
                    owner_only=owner_only,
                )
            else:
                value = self._dispatch(name, frozen, cancel)
            success = name != "run_command" or value["returncode"] == 0
            if name == "inbox_ingest" and value["status"] in {"error", "interrupted"}:
                success = False
            payload = {"ok": success, "result": value}
            if not success:
                payload["error"] = (
                    value.get("error")
                    or "Command failed or was stopped; see its output and return code"
                )
            result = json.dumps(payload, ensure_ascii=False)
        except Exception as exc:
            result = json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        # Redact payloads; the digest still identifies exact arguments for review.
        encoded = json.dumps(frozen, sort_keys=True, ensure_ascii=False)
        summary = {
            "sha256": hashlib.sha256(encoded.encode()).hexdigest(),
            "bytes": len(encoded.encode()),
        }
        if isinstance(frozen, dict):
            summary["fields"] = sorted(frozen)
            for key in ("path", "cwd", "key"):
                if key in frozen and isinstance(frozen[key], str):
                    summary[key] = frozen[key][:200]
        self.database.log_tool(
            name,
            summary,
            approved,
            success,
            json.dumps({"ok": success, "error": json.loads(result).get("error")}),
            conversation_id,
            turn_id,
        )
        return result

    def _dispatch(self, name: str, arguments: dict[str, Any], cancel=None) -> Any:
        if name == "inbox_instagram_senders":
            from .instagram_people import InstagramPeople

            result = InstagramPeople(self.inbox.service).coverage()
            return {
                key: result[key]
                for key in (
                    "messages",
                    "owner_messages",
                    "threads",
                    "direct",
                    "owner_only",
                    "owner_missing",
                    "ambiguous",
                    "unavailable",
                    "profile_name_match",
                )
                if key in result
            }
        if name == "inbox_archive_coverage":
            return archive_coverage(
                self.inbox, arguments["path"], deadline=monotonic() + 4, cancel=cancel
            )
        if name == "inbox_preview" and self.inbox:
            return self.inbox.preview(arguments["path"], deadline=monotonic() + 4, cancel=cancel)
        if name.startswith("inbox_") and self.inbox:
            ops = {
                "inbox_list": self.inbox.discover,
                "inbox_manifest": self.inbox.manifest,
                "inbox_move": self.inbox.move,
                "inbox_ingest": self.inbox.ingest,
                "inbox_undo": self.inbox.undo,
                "inbox_history": self.inbox.history,
            }
            return ops[name](**arguments)
        if name.startswith("learning_"):
            from . import qwen4, qwen4_dataset, qwen4_trial
            from .model_controls import read_policy
            from .personal_learning import PersonalLearning
            from .routing import QWEN_POLICIES

            learner = PersonalLearning(self.inbox.service.settings, self.database)
            model = QWEN_POLICIES.get(read_policy(self.database), qwen4.MODEL)
            if name == "learning_prepare_qwen4":
                return qwen4_dataset.export(learner, arguments["digest"], model)
            result = qwen4_dataset.preview(learner, model)
            ready = qwen4_trial.installed(model)
            result["available"] = ready
            fit = (
                qwen4_dataset.trial_fit(model, result["pairs"], result["holdout_groups"])
                if ready
                else None
            )
            counts = fit or result
            result["split_overlap"] = qwen4_dataset.has_split_overlap(result, fit)
            result["trial_ready"] = bool(
                ready
                and counts["train_count"]
                and counts["evaluation_count"]
                and not result["split_overlap"]
            )
            if fit:
                result["trial_counts"] = {k: v for k, v in fit.items() if k != "lengths"}
            result["matching_trial"] = bool(
                ready and result["count"] and qwen4_trial.latest(model, result["digest"])
            )
            return {
                key: result[key]
                for key in (
                    "model",
                    "counts",
                    "train_count",
                    "evaluation_count",
                    "available",
                    "trial_ready",
                    "split_overlap",
                    "matching_trial",
                    "digest",
                    "trial_counts",
                )
                if key in result
            }
        if name == "list_files":
            return self.files.entries(
                arguments.get("path", "."),
                arguments.get("recursive", False),
                arguments.get("max_entries", 100),
            )
        if name == "read_file":
            return self.files.read(arguments["path"], arguments.get("max_chars", 20000))
        if name == "write_file":
            return self.files.write(
                arguments["path"], arguments["content"], arguments.get("overwrite", False)
            )
        if name == "remember":
            self.database.upsert_memory(
                arguments["key"], arguments["value"], source="user_approved_tool"
            )
            return {"key": arguments["key"], "stored": True}
        if name == "current_time":
            return datetime.now().astimezone().isoformat(timespec="seconds")
        if name == "run_command":
            return self.sandbox.run(arguments["argv"], arguments.get("cwd", "."), cancel=cancel)
        raise ValueError(f"Unknown tool: {name}")
