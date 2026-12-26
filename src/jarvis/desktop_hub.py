"""Owner controls for the installed Model Chat gateway and desktop shortcuts.

This module is separate from the model tools, CLI scopes and public guest site.
No prompts, credentials or transcripts are retained here.
"""

import importlib.util
import os
import stat
import subprocess
import sys
import threading
from functools import lru_cache
from pathlib import Path

_CONTROL = threading.Lock()
_GUEST_CLIPBOARD_SCRIPT = "guest_clipboard.py"
_DESKTOP = {
    "ask": "ask_desktop.py",
    "copy-password": _GUEST_CLIPBOARD_SCRIPT,
}
_MISSING = "Model Chat is not installed on this host."
_OFF = {"inactive", "failed"}


def _trusted(path):
    if path.resolve(strict=True) != path or not path.is_file():
        raise PermissionError("Check the installed desktop helper.")
    for asset in (path, path.parent):
        info = asset.lstat()
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise PermissionError("Check desktop helper permissions.")
    if path.stat().st_nlink != 1 or not stat.S_ISREG(path.stat().st_mode):
        raise PermissionError("Check desktop helper permissions.")
    return path


@lru_cache(maxsize=1)
def _manager():
    """Import the installed controller, never a user-supplied path or URL."""
    path = Path.home() / "Desktop/model-chat/manage.py"
    if not path.exists():
        raise ValueError(_MISSING)
    spec = importlib.util.spec_from_file_location("_jarvis_guest_host", _trusted(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _desktop_script(action):
    name = _DESKTOP[action]
    module = Path(__file__).resolve()
    root = module.parents[2]
    if module.parent.parent.name == "site-packages":
        # install.py creates a wheel under checkout/.venv. Only that exact layout
        # may resolve the adjacent helpers. Never search PATH or the working directory.
        env = Path(sys.prefix).resolve()
        if env.name != ".venv" or not module.is_relative_to(env):
            raise PermissionError("Use a JARVIS checkout with its own .venv for desktop helpers.")
        root = env.parent
        info = root.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise PermissionError("Check desktop checkout permissions.")
        _trusted(root / "install.py")
    return _trusted(root / "scripts" / name)


def _desktop(action):
    script = _desktop_script(action)
    command = [
        "/usr/bin/systemd-run",
        "--user",
        "--quiet",
        "--collect",
        "--property=StandardOutput=null",
        "--property=StandardError=null",
        "/usr/bin/python3",
        "-I",
        "-B",
        str(script),
    ]
    subprocess.run(
        command,
        timeout=5,
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return {"ok": True}


def _status(mgr):
    state = mgr.service("is-active")
    links = mgr.links(state)
    issue = {}
    try:
        mgr.password_revision()
        ready = True
    except FileNotFoundError:
        ready = False
    except OSError:
        ready = False
        issue["password_error"] = True
    return {
        **issue,
        "state": state,
        "password_set": ready,
        # Only advertise a verified address while the server runs.
        "url": links.primary or "",
        "permanent": bool(links.permanent),
        "problem": links.error,
    }


def _host(app, action, body):
    if action == "ask":
        return _desktop(action)
    mgr = _manager()
    if action == "status":
        return _status(mgr)
    if action == "sessions":
        if mgr.service("is-active") != "active":
            return {"sessions": []}
        try:
            return {"sessions": list(mgr.active_chats(threading.Event()).values())}
        except (OSError, ValueError):
            raise ValueError("Live chats are unavailable. Refresh and try again.") from None
    if action == "copy-password":
        mgr.password_revision()
        return _desktop(action)
    if not _CONTROL.acquire(blocking=False):
        raise ValueError("Another sharing change is in progress.")
    try:
        current = mgr.service("is-active")
        if action == "password":
            if current not in _OFF:
                raise ValueError("Stop sharing before changing the guest password.")
            value = body["password"]
            if (
                not isinstance(value, str)
                or not value.isascii()
                or any(key and key in value for key in (app.token, app.agent_token))
            ):
                raise ValueError("Choose a different guest password.")
            try:
                mgr.change(value)
            except ValueError:
                raise ValueError(
                    "Choose a new password with 14–80 printable characters and no spaces."
                ) from None
        elif action == "start":
            if current not in _OFF:
                raise ValueError("Refresh the server state before starting again.")
            try:
                mgr.password()
            except (OSError, ValueError):
                raise ValueError("Set a guest password first.") from None
            if not mgr.service("start"):
                raise ValueError("Could not start Model Chat. Check the server PC.")
        elif action == "stop":
            if not mgr.service("stop"):
                raise ValueError("Could not confirm shutdown. Refresh the server state.")
        else:
            raise ValueError("Unknown sharing action.")
        return _status(mgr)
    finally:
        _CONTROL.release()


def route(handler, method, path):
    if not path.startswith("/api/desktop/"):
        return False
    app = handler.server.app
    if (
        handler.agent_client
        or method != "POST"
        or handler.path != path
        or app.agent.tools.policy != "ask"
    ):
        raise PermissionError("Use the owner controls in JARVIS.")
    action = path.removeprefix("/api/desktop/")
    if action.startswith("mod-"):
        from . import mod_workshop

        handler._json(mod_workshop.handle(handler, action, app))
        return True
    fields = {"password"} if action == "password" else set()
    if action not in {
        *_DESKTOP,
        "status",
        "sessions",
        "start",
        "stop",
        "password",
        "kit",
        "scene-export",
        "kits",
        "blender",
    }:
        raise ValueError("Unknown desktop control.")
    if action == "kit":
        fields = {"kind"}
    if action == "scene-export":
        fields = {"folder", "source", "preset"}
    body = handler._body(maximum=512)
    handler._keys(body, fields, fields)
    if action in {"kit", "scene-export"}:
        settings = app.agent.settings
        root = app.agent.tools.files.root
        if root.is_relative_to(settings.inbox) or root == settings.home:
            raise PermissionError("Choose a workspace separate from the inbox and JARVIS data.")
    try:
        if action in {"kits", "kit", "blender", "scene-export"}:
            from . import project_kits

            response = project_kits.action(app.agent.tools.files, action, body)
        else:
            response = _host(app, action, body)
    except (OSError, ImportError, subprocess.SubprocessError):
        raise ValueError(
            "The desktop service is unavailable. Check the host and try again."
        ) from None
    handler._json(response)
    return True
