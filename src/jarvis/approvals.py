"""Single-use, expiring decisions bound to immutable action digests."""

import hashlib
import json
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field


def action_digest(name, arguments, *, write_review=None, version=None):
    # Existing two-argument digests are also used for remote create-only requests.
    action = [name, arguments]
    if write_review is not None:
        action.append([write_review, version])
    return hashlib.sha256(
        json.dumps(action, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


@dataclass
class PendingApproval:
    id: str
    digest: str
    deadline: float
    event: threading.Event = field(default_factory=threading.Event)
    decision: bool = False


@dataclass(frozen=True)
class BoundApproval:
    """An individual browser job. Other callbacks keep their two-argument interface."""

    broker: "ApprovalBroker"
    emit: Callable[[dict], None]
    cancel: threading.Event

    def __call__(self, name, arguments, *, write_review=None, version=None):
        return self.broker.request(
            name, arguments, self.emit, self.cancel, write_review=write_review, version=version
        )


class ApprovalBroker:
    def __init__(self, timeout=120):
        self.timeout = timeout
        self.pending = {}
        self.lock = threading.Lock()

    def bind(self, emit, cancel):
        return BoundApproval(self, emit, cancel)

    def request(self, name, arguments, emit, cancel, *, write_review=None, version=None):
        digest = action_digest(name, arguments, write_review=write_review, version=version)
        pending = PendingApproval(
            secrets.token_urlsafe(24), digest, time.monotonic() + self.timeout
        )
        with self.lock:
            self.pending[pending.id] = pending
        try:
            emit(
                {
                    "type": "approval",
                    "id": pending.id,
                    "digest": digest,
                    "name": name,
                    "arguments": arguments,
                    **({"write_review": write_review} if write_review is not None else {}),
                    "expires_in": self.timeout,
                }
            )
            while not pending.event.wait(0.1):
                if cancel.is_set() or time.monotonic() >= pending.deadline:
                    return False
            return pending.decision and not cancel.is_set() and time.monotonic() < pending.deadline
        finally:
            with self.lock:
                self.pending.pop(pending.id, None)
            emit({"type": "approval_closed", "id": pending.id})

    def resolve(self, approval_id, digest, decision):
        with self.lock:
            pending = self.pending.get(approval_id)
            if pending is None or pending.event.is_set() or time.monotonic() >= pending.deadline:
                raise ValueError("Approval expired, already used, or not found")
            if (
                not isinstance(digest, str)
                or not secrets.compare_digest(pending.digest, digest)
                or type(decision) is not bool
            ):
                raise ValueError("Approval does not match this action")
            pending.decision = decision
            pending.event.set()
