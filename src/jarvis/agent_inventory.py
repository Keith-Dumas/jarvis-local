"""Browser controls for local PC registrations staged by the trusted worker kit."""

import os
import threading
import time
from itertools import islice

from . import agent_nodes

_MAX_FILES = 256
_CHANGED = "PC registration changed or is unavailable. Refresh the list and try again."


def _discover(registry):
    """Inspect registration metadata locally. Never open keys or initiate connections."""
    root = registry.root
    try:
        agent_nodes.private(root, folder=True)
        with os.scandir(root) as files:
            names = {entry.name for entry in islice(files, _MAX_FILES + 1)}
    except FileNotFoundError:
        return {}, []
    except (ValueError, OSError):
        return {}, ["Check ownership and private permissions on the PC registration folder."]
    if len(names) > _MAX_FILES:
        return {}, ["Too many files in the PC registration folder. Review it before setup."]

    issues = set()
    records = {}
    # Match Registry._snapshots ordering and count paused and expired PCs toward its cap.
    for file in sorted(names):
        name, _, suffix = file.rpartition(".")
        if suffix == "key" and name + ".json" not in names:
            issues.add("A PC key is missing its registration. Finish setup with the worker kit.")
        if suffix != "json":
            continue
        if not agent_nodes.valid_name(name):
            issues.add("A PC registration has an invalid or reserved name.")
            continue
        if name + ".key" not in names:
            issues.add("A PC registration is missing its key. Finish setup with the worker kit.")
            continue
        try:
            agent_nodes.private(root / file)
            agent_nodes.private(root / (name + ".key"))
        except (ValueError, OSError):
            issues.add("Check PC file ownership, size and private permissions. Links are blocked.")
            continue
        try:
            item, stamp = registry._read(name, with_stamp=True)
        except ValueError:
            issues.add(
                "A PC registration is invalid. Check its format, profile and private address."
            )
            continue
        if len(records) == agent_nodes.MAX_WORKERS:
            issues.add(f"Only the first {agent_nodes.MAX_WORKERS} registered PCs are available.")
            break
        # A prior click cannot enable a replacement registration or a rotated key.
        revision = agent_nodes.revision(name, stamp)
        records[name] = item, revision
    return records, sorted(issues)


def chat_reserved(team, name):
    """Read without acquiring app.lock. Role changes already hold team.lock."""
    app = getattr(team, "app", None)
    chat = getattr(app, "team_chat", None)
    shared = getattr(app, "shared_chat", None)
    return bool((chat and name in chat.selected) or (shared and shared.busy()))


class Inventory:
    def __init__(self, team, *, remote_access=None):
        self.team = team
        self.registry = team.registry
        # The web scheduler supplies its revocable permission. The standalone
        # registry still applies all its own Compute and registration guards.
        self.remote_access = remote_access
        self.checking = threading.Lock()

    def snapshot(self):
        with self.registry.lock:
            records, issues = _discover(self.registry)
        pcs = []
        for item, revision in records.values():
            row = self.registry._reservation(item) or self.registry._row(item)
            pc = dict(
                id=row["id"],
                label=row["label"],
                model=row["model"],
                state=row["reason"].lower() or "enabled",
                expires_at=row["expires_at"],
                revision=revision,
            )
            if row.get("dedicated"):
                pc.update(dedicated=True, saved_enabled=row["saved_enabled"])
                if row["reason"] != "Expired":
                    pc["state"] = "dedicated"
                if "compute_id" in row:
                    pc["compute_id"] = row["compute_id"]
            pcs.append(pc)
        return dict(limit=agent_nodes.MAX_WORKERS, pcs=pcs, issues=issues)

    def _current(self, name, revision):
        if self.team.closed or self.team.running or chat_reserved(self.team, name):
            raise ValueError("Stop the current task before changing PCs.")
        records, _ = _discover(self.registry)
        if name not in records or revision != records[name][1]:
            raise ValueError(_CHANGED)
        item = records[name][0]
        if item["expires"] <= time.time():
            raise ValueError("This PC registration expired. Renew it with the worker kit.")
        return item

    def _save(self, item, enabled):
        if item["enabled"] != enabled:
            try:
                agent_nodes.save(self.registry.root, dict(item, enabled=enabled))
            except agent_nodes.MiningOnly:
                raise
            except (ValueError, OSError):
                raise ValueError("Could not save PC settings. Check local permissions.") from None
            self.registry.cache.pop(item["id"], None)

    def update(self, body):
        if set(body) != {"action", "agent", "revision"} or not agent_nodes.valid_name(
            body["agent"]
        ):
            raise ValueError("Choose a registered PC and an action.")
        name, action, revision = body["agent"], body["action"], body["revision"]
        if action not in ("check", "enable", "disable") or not isinstance(revision, str):
            raise ValueError("Choose a valid PC action and revision.")

        with self.team.lock, self.registry.lock:
            if action != "disable" and self.remote_access is not None:
                access = self.remote_access()
            item = self._current(name, revision)
            if action == "disable":
                self._save(item, False)
                return dict(
                    ok=True,
                    agent=name,
                    enabled=False,
                    online=False,
                    capabilities=[],
                    message="PC paused.",
                )

        # Hold neither the scheduling nor the registry lock across SSH. A paused PC
        # gets just this explicit health request and stays outside the task roster.
        if not self.checking.acquire(blocking=False):
            raise ValueError("A PC check is in progress. Try again shortly.")
        try:
            if item["enabled"]:
                row = self.registry.probe(item, fresh=True)
            else:
                row = self.registry._health(dict(item, enabled=True))
            with self.team.lock, self.registry.lock:
                if self.remote_access is not None:
                    self.remote_access(access)
                item = self._current(name, revision)
                # Checking an already enabled registration does not call save.
                # Recheck the independent Compute role after the network wait.
                agent_nodes._require_agent(self.registry.root, item)
                if not row["online"]:
                    raise ValueError(
                        "PC verification failed. Check its connection, worker, model and expiry."
                    )
                if action == "enable":
                    self._save(item, True)
                enabled = action == "enable" or item["enabled"]
                return dict(
                    ok=True,
                    agent=name,
                    enabled=enabled,
                    online=True,
                    capabilities=row["capabilities"],
                    message="PC verified and enabled." if enabled else "PC verified. Still paused.",
                )
        except agent_nodes.MiningOnly:
            self.registry._invalidate_health(name)
            raise
        finally:
            self.checking.release()
