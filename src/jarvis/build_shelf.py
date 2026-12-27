"""Browser-only workspace inventory, source preview and descriptor-based reveal."""

import codecs
import hashlib
import heapq
import json
import os
import re
import stat
import subprocess
from collections import deque
from contextlib import contextmanager
from pathlib import Path

from .read_snapshot import snapshot as read_snapshot

_LANGUAGES = {
    ".py": "Python",
    ".rs": "Rust",
    ".html": "HTML",
    ".htm": "HTML",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".css": "CSS",
    ".c": "C",
    ".cpp": "C++",
    ".cc": "C++",
    ".cs": "C#",
    ".go": "Go",
    ".java": "Java",
    ".obj": "3D mesh",
    ".glb": "GLB model",
    ".stl": "STL model",
    ".kt": "Kotlin",
    ".swift": "Swift",
    ".rb": "Ruby",
    ".lua": "Lua",
}
_SKIP = {"__pycache__", "node_modules", "target", "vendor", "venv"}
_SCAN_LIMIT = 2_000
_DISPLAY_LIMIT = 100
_PREVIEW_BYTES = 32 * 1024
_PREVIEW_LINES = 240
_CHECK_BYTES = 512 * 1024
_CACHED_PATHS = 1024
_CHANGED = "The file changed or moved. Refresh My builds."
_BAD_TEXT = "Preview needs a UTF-8 text file. Check this file in your editor."
_PORTAL_ERROR = "Could not show the folder on this PC. Copy the path and use your file manager."


def _recent_checks(db):
    """Cache only receipt fields. A database commit invalidates this view."""
    with read_snapshot(db, "build_receipts") as (conn, cache):
        if "checks" in cache:
            return cache["checks"].copy()
        checks = _load_checks(conn)
        if len(checks) <= _CACHED_PATHS:
            cache["checks"] = checks.copy()
        return checks


def _load_checks(conn):
    """Only host-recorded receipts for completed, non-project assistant messages."""
    found = {}
    # Bound the scan itself, even on a database with no previous builds.
    rows = conn.execute(
        """
        SELECT CASE WHEN json_valid(m.metadata) THEN
                   CASE WHEN json_type(m.metadata, '$.build_checks')='array'
                         AND coalesce(json_extract(m.metadata,'$.partial'),0)=0
                         AND coalesce(json_array_length(m.metadata,'$.tool_calls'),0)=0
                        THEN json_extract(m.metadata,'$.build_checks') END
               END
        FROM messages m
        JOIN turns t ON t.id=m.turn_id AND t.conversation_id=m.conversation_id
        WHERE m.id IN (SELECT id FROM messages ORDER BY id DESC LIMIT 256)
        AND m.role='assistant' AND t.status='complete'
        AND NOT EXISTS (SELECT 1 FROM conversation_projects p
                        WHERE p.conversation_id=m.conversation_id)
        ORDER BY m.id DESC LIMIT 128
        """
    )
    for row in rows:
        if not row[0] or len(row[0]) > 65536:
            continue
        try:
            checks = json.loads(row[0])
        except (ValueError, RecursionError):
            continue
        if not isinstance(checks, list):
            continue
        for check in reversed(checks):
            if not isinstance(check, dict):
                continue
            path = check.get("path")
            if not isinstance(path, str) or len(path) > 4096 or path in found:
                continue
            # A new save without a valid check supersedes an older success.
            found[path] = None
            kind, success, digest = check.get("kind"), check.get("success"), check.get("sha256")
            if (
                kind in ("compile", "script", "test")
                and type(success) is bool
                and isinstance(digest, str)
                and re.fullmatch("[0-9a-f]{64}", digest)
            ):
                found[path] = (kind, success, digest)
    return found


def _key(path, info):
    identity = (path, info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size)
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def _discover(agent, *, versions=None):
    files = agent.tools.files
    settings = agent.settings
    if files.root.is_relative_to(settings.inbox) or files.root == settings.home:
        raise PermissionError("Choose a workspace separate from the inbox and JARVIS data.")
    return _scan(files, {settings.home, settings.inbox, settings.database}, versions=versions)


def _language(name):
    if name == "project.godot":
        return "Godot"
    _, dot, extension = name.rpartition(".")
    if not dot:
        return None
    extension = extension.lower()
    if extension == "json" and name.lower().endswith(".jarvis.json"):
        return "AI app"
    return _LANGUAGES.get("." + extension)


def _scan(
    files, protected, base=Path("."), *, include=None, check=None, versions=None, suffix=None
):
    """Bounded breadth-first scan. Never follow workspace links, even to other directories."""
    queue = deque([base])
    items, executables = [], {}
    excluded = {str(p.relative_to(files.root)) for p in protected if p.is_relative_to(files.root)}
    remaining = _SCAN_LIMIT
    limited = False
    while queue and remaining:
        if check:
            check()
        parent = queue.popleft()
        prefix = str(parent) + "/" if parent.parts else ""
        try:
            with (
                files.opened(str(parent), os.O_RDONLY | os.O_DIRECTORY) as fd,
                os.scandir(fd) as entries,
            ):
                for entry in entries:
                    if not remaining:
                        limited = True
                        break
                    remaining -= 1
                    name = entry.name
                    if name.startswith(".") or not name.isprintable() or name in _SKIP:
                        continue
                    relative = prefix + name
                    if relative in excluded:
                        continue
                    try:
                        # Reject irrelevant assets before allocating Path objects or
                        # checking every component. Skips still use the scan budget.
                        directory = entry.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    if not directory and suffix is not None and not name.endswith(suffix):
                        continue
                    language = None if directory else _language(name)
                    if (
                        not directory
                        and not language
                        and ("." in name or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]*", name))
                    ):
                        continue
                    if include and not include(Path(relative)):
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        path = Path(relative)
                        if len(path.parts) <= len(base.parts) + 4:
                            queue.append(path)
                        else:
                            limited = True
                    elif not directory and stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        if language:
                            item = (info.st_mtime_ns, relative, language)
                            items.append(item)
                            # A selection only needs stats for the top display window.
                            # Keep ties in the same path order as the final sort.
                            if versions is not None:
                                if len(versions) < _DISPLAY_LIMIT:
                                    heapq.heappush(versions, (item, info))
                                else:
                                    heapq.heappushpop(versions, (item, info))
                        elif info.st_mode & stat.S_IXUSR:
                            executables[parent, _slug(name)] = name
        except OSError:
            if parent == base:
                raise ValueError("Cannot open the workspace. Check Files and access.") from None
            limited = True
    return sorted(items, reverse=True), executables, bool(queue) or limited


def _slug(name):
    return re.sub("[-_ ]", "", name.casefold())


def _verified_check(check, fd, info):
    """Check only the entry file. A sibling binary or dependency has no implied approval."""
    kind, success, digest = check
    body = os.read(fd, info.st_size + 1)
    if len(body) != info.st_size or hashlib.sha256(body).hexdigest() != digest:
        return None
    if os.fstat(fd).st_ctime_ns != info.st_ctime_ns:
        return None
    return {"kind": kind, "success": success}


def _project(files, relative, language, info, binaries, check=None):
    path = Path(relative)
    folder = path.parent
    starter = path.name.lower() in {"main.rs", "main.py", "app.py", "__main__.py", "index.html"}
    if path.name == "main.rs" and folder.name == "src" and folder.parent.name:
        folder = folder.parent
    name = folder.name if starter and folder.name else path.stem
    if language == "AI app":
        name = path.name[: -len(".jarvis.json")] or path.name
    if language == "Godot":
        # The project marker identifies its folder. Never parse embedded settings.
        name = folder.name or files.root.name
    binary = binaries.get((path.parent, _slug(name))) if language == "Rust" else None
    return dict(
        id=_key(relative, info),
        name=name,
        language=language,
        entry=relative,
        binary=binary,
        check=check,
        modified=info.st_mtime_ns // 1_000_000,
    )


def _inventory(files, items, binaries, checks):
    projects = []
    budget = 4 * 1024 * 1024
    clipped = False
    for _, relative, language in items:
        if len(projects) >= _DISPLAY_LIMIT * 2 or (
            len(projects) >= _DISPLAY_LIMIT and language != "AI app"
        ):
            clipped = True
            continue
        try:
            with files.opened(relative) as fd:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    continue
                check = None
                if (
                    language != "Godot"
                    and checks.get(relative)
                    and info.st_size <= min(budget, _CHECK_BYTES)
                ):
                    budget -= info.st_size
                    check = _verified_check(checks[relative], fd, info)
                projects.append(_project(files, relative, language, info, binaries, check))
        except OSError:
            continue  # vanished, inaccessible, or replaced during the scan
    return projects, clipped


def snapshot(agent, *, receipts=True):
    files = agent.tools.files
    items, binaries, limited = _discover(agent)
    checks = {}
    if receipts and any(language != "Godot" for _, _, language in items):
        checks = _recent_checks(agent.database)
    projects, clipped = _inventory(files, items, binaries, checks)
    return dict(
        workspace=str(files.root),
        builds=projects,
        limited=limited or clipped,
        reveal=agent.tools.policy != "read-only" and _portal_available(),
    )


def _portal_available():
    return os.access("/usr/bin/gdbus", os.X_OK)


def _show_folder(fd):
    # The desktop portal selects the given file in its containing directory.
    # Pass only an already-open descriptor. No path, shell or executable from the workspace.
    try:
        subprocess.run(
            [
                "/usr/bin/gdbus",
                "call",
                "--session",
                "--timeout",
                "3",
                "--dest",
                "org.freedesktop.portal.Desktop",
                "--object-path",
                "/org/freedesktop/portal/desktop",
                "--method",
                "org.freedesktop.portal.OpenURI.OpenDirectory",
                "",
                f"handle {fd}",
                "{}",
            ],
            env={
                k: os.environ[k]
                for k in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR")
                if k in os.environ
            },
            pass_fds=(fd,),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=4,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError(_PORTAL_ERROR) from None


def _find(agent, key):
    """Use a fresh scan to identify one candidate without opening its peers."""
    versions = []
    items, binaries, _ = _discover(agent, versions=versions)
    files = agent.tools.files
    for (_, relative, language), info in sorted(versions, reverse=True):
        if _key(relative, info) == key:
            # Its rank can only improve if a newer candidate is unreadable.
            # _selected still verifies access and identity on a pinned descriptor.
            return _project(files, relative, language, info, binaries)
    if len(items) > _DISPLAY_LIMIT:
        # An unreadable newer file can bring an older entry onto the shelf.
        # In this case account for all open failures using the exact listing rules.
        projects, _ = _inventory(files, items, binaries, {})
        for item in projects:
            if item["id"] == key:
                return item
    raise ValueError(_CHANGED)


@contextmanager
def _selected(agent, key):
    """Only a visible, current entry can be opened. A caller never supplies a path."""
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("Choose a build from the workspace.")
    item = _find(agent, key)
    relative = item["entry"]
    try:
        with agent.tools.files.opened(relative) as fd:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or _key(relative, info) != key:
                raise ValueError(_CHANGED)
            yield item, fd, info
    except OSError:
        raise ValueError(_CHANGED) from None


def reveal(agent, key):
    if agent.tools.policy == "read-only":
        raise PermissionError("Copy the path to locate the file in read-only mode.")
    with _selected(agent, key) as (_, fd, _):
        try:
            _show_folder(fd)
        except ValueError:
            agent.database.log_tool("build_reveal", {"id": key}, True, False, "desktop unavailable")
            raise
        agent.database.log_tool("build_reveal", {"id": key}, True, True, "sent to desktop")
        return {"sent": True}


def _source(fd, size):
    """Decode a bounded UTF-8 prefix without splitting the last code point."""
    expected = min(_PREVIEW_BYTES, size)
    raw = os.pread(fd, expected, 0)
    if len(raw) != expected:
        raise ValueError(_CHANGED)
    truncated = expected < size
    try:
        text = codecs.getincrementaldecoder("utf-8-sig")().decode(raw, final=not truncated)
    except UnicodeDecodeError:
        raise ValueError(_BAD_TEXT) from None
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", text):
        raise ValueError(_BAD_TEXT)
    # Expose directional overrides as escapes so the visible code keeps its order.
    text = re.sub(
        r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]",
        lambda match: f"\\u{ord(match[0]):04x}",
        text,
    )
    lines = text.splitlines()
    return lines[:_PREVIEW_LINES], truncated or len(lines) > _PREVIEW_LINES


def preview(agent, key):
    """Return text only to the local browser after a specific user selection."""
    with _selected(agent, key) as (item, fd, info):
        path = item["entry"]
        if item["language"] in {"GLB model", "STL model"}:
            raise ValueError("Open binary models in a 3D viewer.")
        lines, truncated = _source(fd, info.st_size)
        check = None
        if item["language"] != "Godot" and info.st_size <= _CHECK_BYTES:
            recent = _recent_checks(agent.database).get(path)
            if recent:
                check = _verified_check(recent, fd, info)
        # The descriptor pins the bytes, but an ancestor may have been renamed.
        # Reopen from the workspace root to check that the path still matches.
        with agent.tools.files.opened(path) as current:
            if _key(path, os.fstat(current)) != key:
                raise ValueError(_CHANGED)
        return dict(id=key, entry=path, lines=lines, truncated=truncated, check=check)


def confirm_entry(agent, key):
    """Revalidate the selection without transferring the preview a second time."""
    if agent.tools.policy == "read-only":
        raise PermissionError("Workspace writes are disabled in read-only mode.")
    with _selected(agent, key) as (item, _, _):
        return {"id": key, "entry": item["entry"]}


def route(handler, method, path):
    actions = {
        "/api/builds/reveal": reveal,
        "/api/builds/preview": preview,
        "/api/builds/confirm": confirm_entry,
    }
    if path not in {"/api/builds", "/api/builds/map"} and path not in actions:
        return False
    if handler.agent_client:
        raise PermissionError("Open My builds in the local app.")
    agent = handler.server.app.agent
    if method == "GET" and path == "/api/builds":
        data = snapshot(agent)
        handler.server.app.build_verifier.annotate(data["builds"])
        handler._json(data)
    elif method == "POST" and path == "/api/builds/map":
        from .code_map import lookup

        body = handler._body(maximum=1024)
        handler._keys(body, {"query"}, {"query"})
        current = snapshot(agent, receipts=False)
        visible = {item["entry"]: item["id"] for item in current["builds"]}
        result = lookup(agent.tools, query=body["query"], visible=visible, settings=agent.settings)
        result["limited"] |= current["limited"]
        handler._json(result)
    elif method == "POST" and path in actions:
        body = handler._body(maximum=256)
        handler._keys(body, {"id"}, {"id"})
        data = actions[path](agent, body["id"])
        if path == "/api/builds/preview":
            handler.server.app.build_verifier.annotate([data])
        handler._json(data)
    else:
        handler._json({"error": "Not found"}, 404)
    return True
