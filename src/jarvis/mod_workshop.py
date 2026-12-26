"""Private Minecraft Java projects. Build from local source, never from an uploaded archive."""

import io
import json
import os
import re
import secrets
import stat
import tempfile
import threading
import time
import zipfile

from . import build_shelf, mod_compile, mod_inspect, project_kits

_PROFILES = {"forge": mod_compile.FORGE, "fabric": mod_compile.FABRIC}
_FIELDS = {"name", "mod_id", "dependency", "loader", "minecraft", "recipes", "folder"}
_FOLDER = re.compile(r"Mod-([a-z][a-z0-9_]{1,63})-[0-9a-f]{8}")
_ID = re.compile("[a-z][a-z0-9_]{1,63}")
_ITEM = re.compile(
    r"[a-z0-9_][a-z0-9._-]{0,63}:[a-z0-9_][a-z0-9._-]{0,63}(?:/[a-z0-9_][a-z0-9._-]{0,63}){0,4}"
)
_RESERVED = {
    "java",
    "minecraft",
    "forge",
    "neoforge",
    "fabricloader",
    "fabric",
    "class",
    "default",
    "this",
    "package",
    "private",
    "import",
    "public",
    "static",
    "new",
}
_GATE = threading.Lock()
_MISSING = "Reopen a project created in the Minecraft workshop."
_VERSION = "1.0.0"


def _json(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=True) + "\n").encode()


def _validate(data):
    if (
        not isinstance(data, dict)
        or set(data) != _FIELDS
        or not all(isinstance(data[k], str) for k in _FIELDS - {"recipes"})
    ):
        raise ValueError("Check the project settings.")
    game, loader = data["minecraft"], data["loader"]
    if game not in _PROFILES.get(loader, {}):
        raise ValueError("Choose a supported game and loader combination.")
    key = data["mod_id"]
    if key in mod_compile.JAVA_RESERVED:
        raise ValueError("That ID is a Java keyword. Try a name like field_kit.")
    if not _ID.fullmatch(key) or key in _RESERVED:
        raise ValueError(
            "Use a unique ID of 2–64 lowercase letters, digits and underscores. Start with a letter."
        )
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 _.'+-]{0,63}", data["name"]):
        raise ValueError("Give the mod a short name using letters, numbers and spaces.")
    dep = data["dependency"]
    if dep:
        pattern = _ID if loader == "forge" else re.compile("[a-z][a-z0-9_-]{1,63}")
        if not pattern.fullmatch(dep) or dep in _RESERVED or dep == key:
            raise ValueError(
                "Use the original mod ID for the dependency and a different ID for your add-on."
            )
    if data["folder"] and not _FOLDER.fullmatch(data["folder"]):
        raise ValueError(_MISSING)
    recipes = data["recipes"]
    if type(recipes) is not list or len(recipes) > 16:
        raise ValueError("Choose up to 16 recipes.")
    seen = set()
    for row in recipes:
        if not isinstance(row, dict) or set(row) != {"inputs", "output", "count"}:
            raise ValueError("Check the recipe fields.")
        items = row["inputs"]
        if not isinstance(items, list) or not 1 <= len(items) <= 9:
            raise ValueError("Use one to nine ingredients per recipe.")
        if type(row["count"]) is not int or not 1 <= row["count"] <= 64:
            raise ValueError("Choose an output of 1–64 items.")
        for item in [*items, row["output"]]:
            if not isinstance(item, str) or len(item) > 180 or not _ITEM.fullmatch(item):
                raise ValueError("Use exact item IDs like minecraft:gravel.")
            if item.split(":", 1)[0] not in {"minecraft", dep}:
                raise ValueError("Use items from Minecraft or enter the matching base mod ID.")
        fingerprint = tuple(sorted(items))
        if fingerprint in seen:
            raise ValueError("Two recipes use the same ingredients. Change or remove one.")
        seen.add(fingerprint)


def _recipe(game, row):
    old = game == "1.20.1"
    items = [{"item": item} for item in row["inputs"]] if game.startswith("1.") else row["inputs"]
    result = {("item" if old else "id"): row["output"], "count": row["count"]}
    return dict(
        type="minecraft:crafting_shapeless", category="misc", ingredients=items, result=result
    )


def _metadata(d):
    key, game, loader, dep = (d[k] for k in ["mod_id", "minecraft", "loader", "dependency"])
    name = d["name"]
    if loader == "fabric":
        java = {"1.20.1": "17", "1.21.1": "21"}.get(game, "25")
        deps = {
            "fabricloader": ">=0.16.0" if game.startswith("1.") else ">=0.19.5",
            "minecraft": game,
            "java": ">=" + java,
        }
        if dep:
            deps[dep] = "*"
        meta = {
            "schemaVersion": 1,
            "id": key,
            "version": _VERSION,
            "name": name,
            "environment": "*",
            "entrypoints": {"main": [f"local.{key}.PrivateMod"]},
            "depends": deps,
        }
        return {"fabric.mod.json": _json(meta)}
    major = mod_compile.FORGE[game].split(".")[0]
    text = f'''modLoader="javafml"
loaderVersion="[{major},)"
license="All Rights Reserved"
[[mods]]
modId="{key}"
version="{_VERSION}"
displayName="{name}"
description="Private local mod."
'''
    deps = {"forge": f"[{major},)", "minecraft": f"[{game}]"}
    if dep:
        deps[dep] = "[0,)"
    for mod, version in deps.items():
        order = "AFTER" if mod == dep else "NONE"
        text += f'''
[[dependencies.{key}]]
modId="{mod}"
mandatory=true
versionRange="{version}"
ordering="{order}"
side="BOTH"
'''
    pack = {"description": name}
    if game.startswith("1."):
        pack["pack_format"] = 15 if game == "1.20.1" else 34
    else:
        fmt = {"26.2": 107, "26.4.1": 129}[game]
        pack.update(min_format=[fmt, 1] if game == "26.2" else fmt, max_format=fmt)
    return {"META-INF/mods.toml": text.encode(), "pack.mcmeta": _json({"pack": pack})}


def _archive(parts):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", allowZip64=False) as z:
        for name, data in parts.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = 0o100644 << 16
            z.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()


def _file(files, folder, name, maximum):
    with files.opened(folder + "/" + name) as fd:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= maximum:
            raise ValueError(_MISSING)
        with os.fdopen(os.dup(fd), "rb") as stream:
            data = stream.read(maximum + 1)
        if len(data) != info.st_size or os.fstat(fd).st_ctime_ns != info.st_ctime_ns:
            raise ValueError("The project changed. Please reopen it.")
    return data.decode("utf-8")


def read(files, folder):
    match = _FOLDER.fullmatch(folder) if isinstance(folder, str) else None
    if not match:
        raise ValueError(_MISSING)
    try:
        settings = json.loads(_file(files, folder, "mod-settings.json", 65536))
    except (UnicodeError, json.JSONDecodeError, RecursionError, OSError) as exc:
        raise ValueError("Check mod-settings.json in the project folder.") from exc
    if (
        type(settings) is not dict
        or set(settings) != _FIELDS - {"folder"}
        or settings.get("mod_id") != match[1]
    ):
        raise ValueError(_MISSING)
    settings["folder"] = folder
    _validate(settings)
    return settings


def _guide(d, jar, pack):
    game, loader, dep = d["minecraft"], d["loader"], d["dependency"]
    install = (
        f"Import {pack} as a separate local profile or copy {jar} into its mods folder."
        if pack
        else f"Install the original {dep} separately in a matching test profile. Put {jar} alongside it in mods. The original is never bundled."
    )
    return f"""# {d["name"]}

Minecraft Java {game} · {loader.title()} {_PROFILES[loader][game]} · private build

{install} Use one version of your mod per profile. Back up worlds and test with a new world first. A JAR contains executable code. Check edits before you run it.

The crafting recipes in mod-settings.json are shapeless. Repeat an ingredient to require another slot. Verify the item IDs in your game with advanced tooltips (F3 + H). Compiling a mod cannot verify an installed item's registry or stack limit.

Open Chat → My builds → Edit mod to adjust recipes and rebuild. To change behavior, edit PrivateMod.java first. Keep its package, entry point and mod ID. Rebuilds make a new copy. The in-app compiler provides Java and loader entry points. For new blocks, entities or third-party Java APIs, move the source into a matching full development kit and add the required dependencies.
""".encode()


def build(files, settings):
    _validate(settings)
    d = settings.copy()
    previous = d.pop("folder")
    key, game, loader = d["mod_id"], d["minecraft"], d["loader"]
    if previous:
        saved = read(files, previous)
        if any(saved[k] != d[k] for k in ("mod_id", "minecraft", "loader")):
            raise ValueError("Start a new project to change its ID, loader or game version.")
        source = _file(files, previous, "PrivateMod.java", 131072)
    else:
        source = mod_compile.project_source(loader, key)
    if loader == "forge" and not re.search(r'@Mod\(\s*"' + re.escape(key) + r'"\s*\)', source):
        raise ValueError("Keep the Forge @Mod entry point matching the project ID.")
    classes = mod_compile.compile_source(loader, game, source, key)
    prefix = f"local/{key}/PrivateMod"
    if prefix + ".class" not in classes or not all(
        re.fullmatch(re.escape(prefix) + r"(?:\$[a-zA-Z0-9_$]+)?\.class", n) for n in classes
    ):
        raise ValueError("Keep the PrivateMod class and package name.")
    archive = {"META-INF/MANIFEST.MF": b"Manifest-Version: 1.0\r\n\r\n", **_metadata(d), **classes}
    path = "recipes" if game == "1.20.1" else "recipe"
    for i, row in enumerate(d["recipes"], 1):
        archive[f"data/{key}/{path}/craft_{i}.json"] = _json(_recipe(game, row))
    filename = f"{key}-{loader}-{game}"
    jar = filename + ".jar"
    raw = _archive(archive)
    pack = ""
    data = {"PrivateMod.java": source.encode(), "mod-settings.json": _json(d), jar: raw}
    if not d["dependency"]:
        pack = filename + "-profile.zip"
        loader_id = loader + "-" + _PROFILES[loader][game]
        manifest = dict(
            manifestType="minecraftModpack",
            manifestVersion=1,
            name=d["name"],
            version=_VERSION,
            author="Local",
            files=[],
            overrides="overrides",
            minecraft={"version": game, "modLoaders": [{"id": loader_id, "primary": True}]},
        )
        data[pack] = _archive({"manifest.json": _json(manifest), "overrides/mods/" + jar: raw})
    data["README.md"] = _guide(d, jar, pack)
    folder = f"Mod-{key}-{secrets.token_hex(4)}"
    project_kits._publish(files, folder, data)
    return dict(
        folder=folder,
        entry=folder + "/PrivateMod.java",
        jar=folder + "/" + jar,
        pack=folder + "/" + pack if pack else "",
    )


def _inspect(handler):
    headers = handler.headers
    lengths = headers.get_all("Content-Length", [])
    if (
        "Transfer-Encoding" in headers
        or "Content-Encoding" in headers
        or headers.get_all("Content-Type") != ["application/octet-stream"]
        or len(lengths) != 1
        or not re.fullmatch("[0-9]{1,10}", lengths[0])
        or not 0 < int(lengths[0]) <= mod_inspect.MAX_ARCHIVE_BYTES
    ):
        handler.close_connection = True
        raise ValueError("Select a mod JAR or CurseForge ZIP under 512 MiB.")
    remaining = int(lengths[0])
    deadline = time.monotonic() + 90
    # Anonymous scratch, bounded chunks and one upload at a time. No Inbox import.
    with tempfile.TemporaryFile("w+b") as stream:
        while remaining:
            chunk = handler.rfile.read(min(remaining, 256 * 1024))
            if not chunk or time.monotonic() > deadline:
                handler.close_connection = True
                raise ValueError("Incomplete archive. Choose the file again.")
            stream.write(chunk)
            remaining -= len(chunk)
        stream.seek(0)
        return mod_inspect.inspect_archive(stream)


def handle(handler, action, app):
    if action not in {"mod-inspect", "mod-build", "mod-read", "mod-profiles"}:
        raise ValueError("Unknown mod action.")
    settings = app.agent.settings
    files = app.agent.tools.files
    if files.root.is_relative_to(settings.inbox) or files.root == settings.home:
        raise PermissionError("Choose a workspace separate from the inbox and JARVIS data.")
    if action == "mod-profiles":
        handler._keys(handler._body(maximum=128), set(), set())
        return _PROFILES
    if not _GATE.acquire(blocking=False):
        handler.close_connection = True
        raise ValueError("Another mod action is running. Try again shortly.")
    try:
        if action == "mod-inspect":
            return _inspect(handler)
        if action == "mod-build":
            body = handler._body(maximum=65536)
            handler._keys(body, _FIELDS, _FIELDS)
            result = build(files, body)
            # Let the browser reveal this entry without fetching the entire shelf first.
            # The reveal endpoint still checks visibility, policy and file identity.
            if build_shelf._portal_available():
                try:
                    with files.opened(result["entry"]) as fd:
                        result["reveal_id"] = build_shelf._key(result["entry"], os.fstat(fd))
                except OSError:
                    pass  # A moved file must not make a successful build look like a failure.
            return result
        body = handler._body(maximum=256)
        handler._keys(body, {"folder"}, {"folder"})
        return read(files, body["folder"])
    except OSError:
        raise ValueError(
            "The project or archive could not be read or saved. Check the workspace."
        ) from None
    finally:
        _GATE.release()
