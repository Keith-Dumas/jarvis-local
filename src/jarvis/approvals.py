"""Single-use, expiring decisions bound to immutable action digests."""

import hashlib
import json
import secrets
import threading
import time
from dataclasses import dataclass, field


def action_digest(name, arguments):
    return hashlib.sha256(
        json.dumps(
            [name, arguments], sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
    ).hexdigest()


@dataclass
class PendingApproval:
    id: str
    digest: str
    deadline: float
    event: threading.Event = field(default_factory=threading.Event)
    decision: bool = False


class ApprovalBroker:
    def __init__(self, timeout=120):
        self.timeout = timeout
        self.pending = {}
        self.lock = threading.Lock()

    def request(self, name, arguments, emit, cancel):
        digest = action_digest(name, arguments)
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
