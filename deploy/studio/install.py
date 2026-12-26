"""Opt-in bridge for a compatible, already installed owner Frame Studio service."""

import argparse
import os
import stat
import tempfile
from pathlib import Path

BASE = Path(__file__).parent
FILES = ("jarvis_panel.py", "ui/jarvis-panel.js", "ui/jarvis-panel.css")
PATCHES = {
    "server.py": [
        (
            '    if action == "cancel":\n',
            """    if action == "cancel":
        if request.headers.get("X-Studio-Editor") == "panel":
            job = studio.state()
            if (not job or data != {"id":job["id"]} or
                    getattr(studio, "panel_id", None) != job["id"]):
                raise Busy("This job changed. Reopen the editor to check the active job.")
""",
        ),
        ("import comic_writer\n", "import comic_writer\nimport jarvis_panel\n"),
        (
            '    job = studio.state()\n    if job and job["output"]:',
            """    embedded = request.headers.get("X-Studio-Editor") == "panel"
    job = studio.state()
    if embedded and job and getattr(studio, "panel_id", None) != job["id"]:
        job = None
    if job and job["output"]:""",
        ),
        ('"outputs": outputs(),', '"outputs": [] if embedded else outputs(),'),
        (
            "        return submit(data)",
            """        result = submit(data)
        if request.headers.get("X-Studio-Editor") == "panel":
            studio.panel_id = studio.job["id"]
        return result""",
        ),
        (
            "paths = {\n",
            """panel_access = jarvis_panel.ModelAccess()
paths = {
    "/jarvis-panel.js": "jarvis-panel.js",
    "/jarvis-panel.css": "jarvis-panel.css",
""",
        ),
        (
            '    if request.path == "/jarvis-draft":',
            """    if request.path == "/jarvis-panel":
        return jarvis_panel.shell(request, protected, HOST)
    if request.path == "/jarvis-draft":""",
        ),
        (
            "        r = await handler(request)",
            """        if request.path == "/jarvis-enter":
            r = jarvis_panel.enter(request, ROOT)
        elif request.method == "POST" and request.path in ("/api/prepare", "/api/run", "/api/write"):
            available()
            r = await panel_access.execute(studio, request.path[5:], lambda: handler(request))
        else:
            r = await handler(request)""",
        ),
        (
            '    if action.startswith("jarvis-"):',
            """    if action == "jarvis-panel" and not data:
        return jarvis_panel.issue()
    if action.startswith("jarvis-"):""",
        ),
    ],
    "ui/studio.js": [
        (
            "  const result=await post(name);",
            "  const result=await post(name,name==='cancel'&&location.pathname==='/jarvis-panel'?{id:job?.id}:{});",
        ),
        (
            "'X-Studio-Token':token},body:JSON.stringify(body)",
            "'X-Studio-Token':token,...(location.pathname==='/jarvis-panel'?{'X-Studio-Editor':'panel'}:{})},body:JSON.stringify(body)",
        ),
        (
            "fetch('/api/state',{cache:",
            "fetch('/api/state',{headers:location.pathname==='/jarvis-panel'?{'X-Studio-Editor':'panel'}:{},cache:",
        ),
        ("export function startStudio(draft){", "export function startStudio(draft,initialMode){"),
        (
            "draft?.mode||(location.hash===",
            "draft?.mode||(['comic','image','video','remix','enhance'].includes(initialMode)?initialMode:null)||(location.hash===",
        ),
        (
            "  gallery(state.outputs||[]);",
            """  gallery(state.outputs||[]);
  if(location.pathname==='/jarvis-panel'&&window.parent!==window){
   const current=state.job;
   window.parent.postMessage({type:'studio:job',active:!!active(current),
    progress:current?.progress??null,phase:current?.status||'idle'},'http://127.0.0.1:8765');
  }""",
        ),
    ],
}


def check(path):
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid != os.getuid()
        or info.st_mode & 0o022
    ):
        raise ValueError("Check permissions and ownership of " + path.name)


def update(root, remove=False, dry=False):
    root = root.expanduser().absolute()
    for folder in (root, root / "ui"):
        if (
            folder.resolve(strict=True) != folder
            or folder.stat().st_uid != os.getuid()
            or folder.stat().st_mode & 0o022
        ):
            raise ValueError("Use an owner-controlled Studio directory.")
    changes = {}
    for name in FILES:
        path = root / name
        expected = (BASE / path.name).read_bytes()
        if path.exists() or path.is_symlink():
            check(path)
            if path.read_bytes() != expected:
                raise ValueError("Keep the existing edited bridge file. Resolve changes to " + name)
            if remove:
                changes[path] = None
        elif not remove:
            changes[path] = expected
    for name, edits in PATCHES.items():
        path = root / name
        check(path)
        original = new = path.read_text()
        for old, updated in edits:
            if remove:
                old, updated = updated, old
            if updated in new and (not remove or old not in new):
                continue
            if new.count(old) != 1:
                raise ValueError("Incompatible Studio version. No changes made. Check " + name)
            new = new.replace(old, updated)
        if new != original:
            if path.suffix == ".py":
                compile(new, path.name, "exec")
            changes[path] = new.encode()
    if dry:
        return len(changes)
    # Stage all updates before replacing anything. Only managed snippets are removed.
    staged = {}
    saved = {}
    try:
        for path, data in changes.items():
            saved[path] = path.read_bytes() if path.exists() else None
            if data is not None:
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
                    staged[path] = Path(handle.name)
                    handle.write(data)
                    if saved[path] is not None:
                        os.fchmod(handle.fileno(), path.stat().st_mode & 0o755)
        applied = []
        try:
            for path, data in changes.items():
                if saved[path] is None:
                    os.link(staged[path], path)
                else:
                    check(path)
                    if path.read_bytes() != saved[path]:
                        raise ValueError("A file changed while installing.")
                    if data is None:
                        path.unlink()
                    else:
                        staged[path].replace(path)
                applied.append(path)
        except BaseException:
            for path in reversed(applied):
                if saved[path] is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(saved[path])
            raise
    finally:
        for temp in staged.values():
            temp.unlink(missing_ok=True)
    return len(changes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.home() / ".local/share/frame-studio")
    parser.add_argument("--remove", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    print(
        update(args.root, args.remove, args.dry_run),
        "file changes" + (" planned" if args.dry_run else ""),
    )
