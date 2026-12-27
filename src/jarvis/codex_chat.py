"""Explicit, one-turn consultation. No project, history, tool, or file forwarding."""

import re
import time
from dataclasses import dataclass
from urllib.parse import unquote

from . import codex_lead, subscription_lead, task_notebook
from .projects import ProjectService
from .streaming import Cancelled

_PREFIX = re.compile(
    r"^\s*(?:/codex|(?:jarvis[,\s]+)?(?:please\s+)?(?:ask|use)\s+codex)(?=$|[\s,:.!?])",
    re.I,
)
_INSTRUCTIONS = (
    "Answer this one question directly. You are advising a JARVIS user. "
    "You cannot see their device or perform actions. Do not claim to have run anything. "
    "Start with the answer. Include code only when appropriate."
)


def _check(app, text):
    if app.agent.tools.policy != "ask":
        raise PermissionError("Codex is disabled in read-only mode.")
    if (
        not text
        or len(text) > 12000
        or any(not c.isprintable() and c not in "\t\n\r" for c in text)
    ):
        raise ValueError("After Ask Codex, write a question of up to 12,000 characters.")
    fields = dict(task=text, decoded=unquote(text))
    subscription_lead.checked_text(app, text)
    task_notebook._check_secrets(app, fields)


@dataclass(frozen=True, repr=False)
class Consultation:
    app: object
    task: str
    gate: object

    def __call__(self, prompt, cid, approve, emit, cancel):
        app = self.app
        db = app.agent.database
        if ProjectService(db).for_conversation(cid):
            raise PermissionError("Use Ask Codex in a personal chat.")
        app.team.remote_access(self.gate)
        _check(app, self.task)
        scope = Stop(cancel, self.gate)
        scope.check()
        route = dict(
            model="Codex",
            response_mode="ask_codex",
            task="consult",
            reason="One approved question",
            fallback=False,
        )
        tid = db.start_turn(cid, route, [])
        approved = success = False
        try:
            db.add_message(cid, "user", prompt, turn_id=tid)
            for event in (
                {"type": "route", **route},
                {"type": "sources", "sources": []},
                {"type": "turn", "id": tid},
            ):
                emit(event)
            # The original immutable string, never a mutated preview or model output, is used below.
            approved = (
                approve(
                    "ask_codex",
                    dict(
                        provider="OpenAI Codex via ChatGPT sign-in",
                        task=self.task,
                        sharing="Only this question. No history, Inbox, files or computer tools.",
                        usage="Uses included Codex quota. No paid API fallback.",
                    ),
                )
                is True
            )
            scope.check()
            if not approved:
                answer = "Codex request declined or expired. Nothing was sent."
            else:
                app.team.remote_access(self.gate)
                _check(app, self.task)
                receipt = subscription_lead.Receipt.issue("codex", self.task, {}, {})
                scope.check()
                app.team.remote_access(self.gate)
                receipt.verify(receipt.ticket, "codex", self.task, {}, {}, None)
                _check(app, self.task)
                result = codex_lead.ask(
                    _INSTRUCTIONS,
                    self.task,
                    planning=False,
                    cancel=scope,
                    deadline=time.monotonic() + 300,
                    identity=receipt.identity,
                )
                scope.check()
                app.team.remote_access(self.gate)
                answer = result["answer"]
                subscription_lead.checked_text(app, answer)
                success = True
            scope.check()
            emit({"type": "delta", "text": answer})
            scope.check()
            db.add_message(cid, "assistant", answer, {"external_answer": True}, turn_id=tid)
            db.finish_turn(tid, "complete")
            return answer
        except BaseException as exc:
            stopped = scope.is_set() or isinstance(exc, Cancelled)
            db.finish_turn(
                tid,
                "cancelled" if stopped else "error",
                "Codex cancelled" if stopped else "Codex request unavailable",
            )
            if isinstance(exc, (ValueError, PermissionError, Cancelled)):
                raise
            raise ValueError("Codex unavailable. Check the local connection and sign-in.") from None
        finally:
            db.log_tool(
                "ask_codex",
                {"characters": len(self.task)},
                approved,
                success,
                "Answer received" if success else "No answer",
                cid,
                tid,
            )


@dataclass(frozen=True)
class Stop:
    cancel: object
    gate: object

    def is_set(self):
        return self.cancel.is_set() or self.gate.is_set()

    def check(self):
        if self.is_set():
            raise Cancelled("Codex request stopped.")


def prepare(app, prompt, *, conflict):
    match = _PREFIX.match(prompt)
    if not match:
        return None
    if conflict:
        raise ValueError("Ask Codex separately in Personal Chat, without web search or build mode.")
    task = prompt[match.end() :].lstrip(" \t\r\n,:").strip()
    if task in (".", "?", "!"):
        task = ""
    _check(app, task)
    return Consultation(app, task, app.team.remote_access())
