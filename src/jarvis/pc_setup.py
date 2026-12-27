"""Owner-only pairing. The browser supplies a role, never an SSH command."""

from __future__ import annotations

from . import quick_ai, quick_docs, quick_pc

ROLES = {"compute": quick_pc, "ai": quick_ai, "docs": quick_docs}


def route(handler, method, path):
    if path != "/api/pc-setup":
        return False
    if handler.agent_client or "?" in handler.path:
        raise PermissionError("Open Add PC in the owner app.")
    monitor = handler.server.app.compute
    if method == "GET":
        cards = [
            dict(kind=kind, **item)
            for kind, module in ROLES.items()
            for item in module.registered(monitor)
        ]
        handler._json(
            dict(
                profiles=quick_ai.PROFILES,
                roles=list(ROLES),
                paired=cards,
                waiting=[
                    item for kind in ROLES for item in quick_pc.waiting(monitor.home.parent, kind)
                ],
                paused=monitor.team.remote_paused,
                stopped=monitor._stopped(),
            )
        )
        return True
    if method != "POST":
        raise ValueError("Choose a setup action.")
    body = handler._body(maximum=12288)
    action = body.pop("action", None)
    kind = body.pop("kind", None)
    if not isinstance(kind, str) or kind not in ROLES:
        raise ValueError("Choose what this PC should do.")
    module = ROLES[kind]
    if action == "prepare":
        fields = {"name", "label", "days", "confirmed"}
        if kind == "ai":
            fields.add("profile")
        handler._keys(body, fields, fields)
        if not isinstance(body["name"], str) or not isinstance(body["label"], str):
            raise ValueError("Give this computer a short name.")
        result = module.prepare(monitor, **body)
    elif action in ("recover", "cancel"):
        fields = {"name", "revision", "confirmed"}
        handler._keys(body, fields, fields)
        if action == "cancel":
            result = quick_pc.cancel(monitor, kind, **body)
        else:
            result = quick_pc.recover(monitor, kind, module.repack, **body)
    elif action == "preview":
        handler._keys(body, {"receipt"}, {"receipt"})
        result = module.preview(monitor, **body)
    elif action == "enable" and kind == "docs":
        fields = {"name", "revision", "confirmed", "enabled"}
        handler._keys(body, fields, fields)
        if not isinstance(body["revision"], str) or type(body["enabled"]) is not bool:
            raise ValueError("Choose the document checker to update.")
        result = module.enable(monitor, **body)
    elif action in ("accept", "forget"):
        fields = {"revision", "confirmed", "receipt" if action == "accept" else "name"}
        handler._keys(body, fields, fields)
        if not isinstance(body["revision"], str) or body["confirmed"] is not True:
            raise ValueError("Confirm your selection first.")
        if action == "accept":
            result = module.accept(monitor, **body)
        else:
            result = module.forget(monitor, **body)
    else:
        raise ValueError("Choose an Add PC action.")
    handler._json(result)
    return True
