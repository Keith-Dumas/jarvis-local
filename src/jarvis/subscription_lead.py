"""Review receipts and copy/paste handoffs. No subscription credentials or task storage."""

import hashlib
import json
import re
import secrets
import time
from dataclasses import dataclass

from . import agent_lead, openai_lead
from .agent_requests import parse_proposal

LEADERS = {"codex": "Codex", "claude": "Claude", "chatgpt": "ChatGPT", "other": "Other assistant"}
_LIFETIME = 15 * 60


def validate(provider):
    if type(provider) is not str or provider not in LEADERS:
        raise ValueError("Choose Codex or an assistant for manual review.")


def check():
    """Expose readiness without any user or account identifier."""
    from . import codex_lead

    result = codex_lead.status()
    return {"available": result["available"], "reason": result["reason"]}


def _digest(provider, prompt, choices, peers):
    # Dict insertion order here is significant. The first worker is always local.
    body = (provider, prompt, list(choices.items()), sorted(peers.items()))
    return hashlib.sha256(json.dumps(body, ensure_ascii=False).encode()).digest()


@dataclass(frozen=True, repr=False)
class Receipt:
    ticket: str
    digest: bytes
    expires: float
    wall: float
    identity: str | None

    @classmethod
    def issue(cls, provider, prompt, choices, peers):
        identity = None
        if provider == "codex":
            from . import codex_lead

            info = codex_lead.status(account=True)
            if not info["available"] or not info.get("identity"):
                raise ValueError(info["reason"] or "Sign in to Codex with ChatGPT first.")
            identity = info["identity"]
        return cls(
            secrets.token_hex(24),
            _digest(provider, prompt, choices, peers),
            time.monotonic() + _LIFETIME,
            time.time() + _LIFETIME,
            identity,
        )

    def verify(self, ticket, provider, prompt, choices, peers, role_codes):
        if (
            type(ticket) is not str
            or not ticket.isascii()
            or not secrets.compare_digest(ticket, self.ticket)
            or time.monotonic() >= self.expires
            or time.time() >= self.wall
            or self.digest != _digest(provider, prompt, choices, peers)
        ):
            raise ValueError("Review expired or changed. Review the task and devices again.")
        if provider == "codex":
            if role_codes is not None:
                raise ValueError("Codex chooses roles automatically.")
        elif (
            type(role_codes) is not str
            or len(role_codes) != len(choices)
            or agent_lead.assign(role_codes, choices)[1] != "laptop"
        ):
            raise ValueError("Paste only the permitted role letters in worker order.")


# A Python environment lookup names a variable without including its value.
# Match a whole statement only. No fallback values, comments or other calls.
_GUEST_ENV_LOOKUP = re.compile(
    r"^([ \t]*[a-zA-Z_]\w*[ \t]*)=(?=[ \t]*os\."
    r"""(?:getenv\((["'])[A-Z_][A-Z0-9_]{0,127}\2\)"""
    r"""|environ\[(["'])[A-Z_][A-Z0-9_]{0,127}\3\])[ \t]*\r?$)""",
    re.MULTILINE,
)


def checked_text(app, text, *, guest_reply=False):
    """Guard all text shared outside JARVIS, even a manually copied review."""
    if type(text) is not str or not text.strip() or "\x00" in text:
        raise ValueError("Provide a non-empty text response.")
    try:
        text.encode()
    except UnicodeError:
        raise ValueError("Use valid UTF-8 text.") from None
    if any(token and token in text for token in (app.token, app.agent_token)):
        raise ValueError("Remove authentication tokens before sharing.")
    if guest_reply:
        # Only ignore the assignment operator for this scan. Keep checking
        # both names and the rest of the reply for keys and literal secrets.
        text = _GUEST_ENV_LOOKUP.sub(r"\1 ", text)
    openai_lead.reject_credentials(text)


def finish(app, job, key, answer):
    if not (
        job
        and job["id"] == key
        and job["status"] == "done"
        and job.get("review_packet")
        and job.get("provider") in LEADERS
        and job["provider"] != "codex"
    ):
        raise ValueError("The task is no longer waiting for a pasted answer.")
    if type(answer) is not str or len(answer) > 32768:
        raise ValueError("Paste an answer of up to 32,768 characters.")
    checked_text(app, answer)
    if parse_proposal(answer) is not None:
        raise ValueError("Paste a text answer without workspace requests.")
    answer = answer.strip()
    # A pasted answer is unverified user input, never an authenticated provider response.
    job["results"].append(dict(agent="synthesis", answer=answer, error="", pasted=True))
    job.update(answer=answer, stage="Pasted answer · " + job["leader"], pasted=True)
    del job["review_packet"]
