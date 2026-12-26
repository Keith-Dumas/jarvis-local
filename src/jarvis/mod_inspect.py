"""Read selected Java mod metadata only. No extraction, class loading or network."""

import json
import re
import stat
import struct
import tomllib
import zipfile
import zlib

MAX_ARCHIVE_BYTES = 512 * 1024**2
MAX_ENTRIES = 30_000
MAX_METADATA_BYTES = 512 * 1024
_DIRECTORY_LIMIT = 4 * 1024**2
_LEGACY = "mcmod.info"
_DESCRIPTORS = {
    _LEGACY: "forge",
    "META-INF/mods.toml": "forge",
    "META-INF/neoforge.mods.toml": "neoforge",
    "fabric.mod.json": "fabric",
    "manifest.json": "pack",
}
_MANIFEST = "META-INF/MANIFEST.MF"
_VERSION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._+-]{0,95}")
_TEMPLATE = re.compile(r"\$\{[a-zA-Z_][a-zA-Z0-9_.-]{0,63}\}")
_MC = r"[0-9][a-zA-Z0-9._+-]{0,63}"
_FABRIC = re.compile(rf"(?:>=?|<=?|=|\^|~)?(?:{_MC}(?:\.\*)?|\*)")
_INTERVAL = rf"(?:\[{_MC}\]|[\[(](?:{_MC},(?:{_MC})?|,{_MC})[\])])"
_MAVEN = re.compile(rf"(?:{_MC}|{_INTERVAL}(?:,{_INTERVAL})*)")


class _Unsupported(ValueError):
    """Only these fixed, non-archive diagnostics can be shown to the owner."""


def _require(ok):
    if not ok:
        raise _Unsupported("Unsupported or malformed Minecraft metadata.")


def _directory(stream):
    """Cap both directory bytes and actual entry count before ZipFile allocates records."""
    size = stream.seek(0, 2)
    if not 22 <= size <= MAX_ARCHIVE_BYTES:
        raise _Unsupported("Choose a Java mod or modpack up to 512 MiB.")
    stream.seek(0)
    _require(stream.read(4) == b"PK\x03\x04")
    stream.seek(-22, 2)
    tail = stream.read(22)
    if not tail.startswith(b"PK\x05\x06") or tail[-2:] != b"\0\0":
        stream.seek(max(0, size - 65557))
        tail = stream.read(65557)
    pos = tail.rfind(b"PK\x05\x06")
    _require(pos >= 0 and pos + 22 <= len(tail))
    _, disk, start, local, count, length, offset, comment = struct.unpack_from(
        "<4s4H2LH", tail, pos
    )
    _require(
        not disk
        and not start
        and local == count
        and 0 < count <= MAX_ENTRIES
        and pos + 22 + comment == len(tail)
        and 46 * count <= length <= _DIRECTORY_LIMIT
        and offset + length + 22 + comment == size
    )
    stream.seek(offset)
    directory = stream.read(length)
    _require(len(directory) == length and directory[-20:-16] != b"PK\x06\x07")
    cursor = 0
    for _ in range(count):
        _require(directory[cursor : cursor + 4] == b"PK\x01\x02")
        name, extra, note, volume = struct.unpack_from("<4H", directory, cursor + 28)
        _require(not volume and 0 < name <= 2048)
        cursor += 46 + name + extra + note
    _require(cursor == length)
    return count, offset


def _descriptor(archive, count, offset):
    _require(len(archive.infolist()) == count)
    seen, headers = set(), set()
    total = 0
    for info in archive.infolist():
        name = info.filename.removesuffix("/")
        key = name.casefold()
        mode = stat.S_IFMT(info.external_attr >> 16)
        total += info.file_size
        if (
            info.orig_filename != info.filename
            or not name.isprintable()
            or "\\" in name
            or ":" in name
            or any(part in ("", ".", "..") for part in name.split("/"))
            or key in seen
            or info.header_offset in headers
            or info.header_offset < 0
            or info.header_offset + 30 + info.compress_size > offset
            or mode not in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG)
            or (info.is_dir() and info.file_size)
            or info.flag_bits & ~0x80E
            or info.extract_version >= 45
            or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            or (info.compress_type == zipfile.ZIP_STORED and info.compress_size != info.file_size)
            or info.file_size > MAX_ARCHIVE_BYTES
            or total > 2 * 1024**3
            or info.file_size > max(1024**2, 300 * info.compress_size)
        ):
            raise _Unsupported("This archive has unsafe or unsupported entries.")
        seen.add(key)
        headers.add(info.header_offset)
    matches = [name for name in _DESCRIPTORS if name in archive.NameToInfo]
    if len(matches) != 1:
        raise _Unsupported("Choose one Forge, NeoForge or Fabric mod, or one CurseForge modpack.")
    return matches[0]


def _read(archive, name):
    info = archive.getinfo(name)
    if (
        not 0 < info.file_size <= MAX_METADATA_BYTES
        or info.compress_size > MAX_METADATA_BYTES + 1024
        or info.file_size > max(16384, info.compress_size * 128)
    ):
        raise _Unsupported("The mod metadata is too large or too heavily compressed.")
    with archive.open(info) as member:
        raw = member.read(MAX_METADATA_BYTES + 1)
    _require(len(raw) == info.file_size)
    return raw.decode("utf-8-sig")


def _object(pairs):
    result = dict(pairs)
    _require(len(pairs) == len(result))
    return result


def _invalid_constant(_):
    raise _Unsupported("Invalid metadata number.")


def _manifest_version(archive):
    if _MANIFEST not in archive.NameToInfo:
        return ""
    # Unfold continuation lines in the main JAR section only. Per-entry
    # attributes and signatures are not the implementation version.
    text = _read(archive, _MANIFEST).replace("\r\n", "\n").replace("\r", "\n")
    main = text.partition("\n\n")[0].replace("\n ", "")
    values = re.findall(r"(?im)^Implementation-Version: ([^\n]+)$", main)
    return values[0] if len(values) == 1 and _VERSION.fullmatch(values[0]) else ""


def _version(value):
    _require(isinstance(value, str) and len(value) <= 96)
    if not value:
        return ""
    plain, placeholders = _TEMPLATE.subn("0", value)
    _require(_VERSION.fullmatch(plain))
    return "" if placeholders else value


def _label(value, fallback):
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 128
        or not value.isprintable()
        or any(char in value for char in "<>{}")
        or not value.strip()
    ):
        return fallback
    return value.strip()


def _mod(identifier, version, name, fabric=False):
    pattern = r"[a-z][a-z0-9_-]{1,63}" if fabric else r"[a-z][a-z0-9_]{1,63}"
    _require(isinstance(identifier, str) and re.fullmatch(pattern, identifier))
    return dict(id=identifier, version=_version(version), name=_label(name, identifier))


def _range(value, fabric=False):
    _require(isinstance(value, str) and len(value) <= 160 and value.isprintable())
    if not value:
        return ""
    value, placeholders = _TEMPLATE.subn("0", value)
    if fabric:
        terms = value.split()
        _require(terms and all(_FABRIC.fullmatch(term) for term in terms))
        clean = " ".join(terms)
    else:
        clean = value.replace(", ", ",")
        _require(_MAVEN.fullmatch(clean))
    return "" if placeholders else clean


def _forge(doc, loader):
    rows, dependencies = doc.get("mods"), doc.get("dependencies", {})
    _require(isinstance(rows, list) and 1 <= len(rows) <= 64 and isinstance(dependencies, dict))
    mods, ranges = [], set()
    for row in rows:
        _require(isinstance(row, dict))
        mod = _mod(row.get("modId"), row.get("version", ""), row.get("displayName"))
        mods.append(mod)
        deps = dependencies.get(mod["id"], [])
        _require(isinstance(deps, list) and len(deps) <= 512)
        for dep in deps:
            _require(isinstance(dep, dict))
            if dep.get("type") in ("incompatible", "discouraged"):
                continue
            if dep.get("modId") == "neoforge":
                loader = "neoforge"  # Early NeoForge releases used mods.toml.
            if dep.get("modId") == "minecraft":
                ranges.add(_range(dep.get("versionRange", "")))
    _require(len({item["id"] for item in mods}) == len(mods))
    # Different requirements across submods do not form a single known range.
    return loader, next(iter(ranges)) if len(ranges) == 1 else "", mods


def _legacy_forge(doc):
    # Forge 1.12.x MetadataCollection accepts both a top-level array and a
    # modList wrapper. Its MDK includes the optional mcversion hint. Never
    # present this descriptor as a target for the current workshop compiler.
    rows = doc.get("modList") if isinstance(doc, dict) else doc
    _require(isinstance(rows, list) and 1 <= len(rows) <= 64)
    mods, ranges = [], set()
    for row in rows:
        _require(isinstance(row, dict))
        mods.append(_mod(row.get("modid"), row.get("version", ""), row.get("name")))
        ranges.add(_range(row.get("mcversion", "")))
    _require(len({mod["id"] for mod in mods}) == len(mods))
    return next(iter(ranges)) if len(ranges) == 1 else "", mods


def _fabric(doc):
    mod = _mod(doc.get("id"), doc.get("version", ""), doc.get("name"), fabric=True)
    deps = doc.get("depends", {})
    _require(isinstance(deps, dict))
    value = deps.get("minecraft", "")
    choices = value if isinstance(value, list) else [value]
    _require(1 <= len(choices) <= 16)
    ranges = [_range(item, fabric=True) for item in choices]
    joined = " || ".join(ranges) if all(ranges) else ""
    _require(len(joined) <= 256)
    return "fabric", joined, [mod]


def _pack(doc):
    _require(doc.get("manifestType") == "minecraftModpack")
    revision = doc.get("manifestVersion", 1)
    _require(type(revision) is int and revision == 1)
    game, files = doc.get("minecraft"), doc.get("files")
    _require(isinstance(game, dict) and isinstance(files, list) and len(files) <= 10_000)
    version, loaders = game.get("version"), game.get("modLoaders")
    _require(isinstance(version, str) and re.fullmatch(_MC, version))
    _require(isinstance(loaders, list) and 1 <= len(loaders) <= 16)
    candidates = []
    for row in loaders:
        _require(isinstance(row, dict) and type(row.get("primary", True)) is bool)
        token = row.get("id")
        _require(isinstance(token, str) and _VERSION.fullmatch(token))
        if row.get("primary", len(loaders) == 1):
            candidates.append(token)
    _require(len(candidates) == 1)
    loader, _, build = candidates[0].lower().partition("-")
    if loader == "fabric":
        build = build.removeprefix("loader-")
    if loader not in ("fabric", "forge", "neoforge"):
        loader, build = "unknown", ""
    ids = set()
    required = 0
    for file in files:
        _require(isinstance(file, dict))
        for name in ("projectID", "fileID"):
            n = file.get(name)
            _require(type(n) is int and 0 < n <= 2**31 - 1)
        _require(type(file.get("required", True)) is bool and file["projectID"] not in ids)
        ids.add(file["projectID"])
        required += int(file.get("required", True))
    # Project/file references identify CurseForge downloads, never Java mod IDs.
    return dict(
        kind="modpack",
        loader=loader,
        minecraft=version,
        mods=[],
        count=len(files),
        required_count=required,
        project=_label(doc.get("name"), ""),
        version=_version(doc.get("version", "")),
        loader_version=_version(build),
    )


def inspect_archive(stream):
    """Inspect one already-open seekable binary stream, preserving its position."""
    initial = None
    try:
        initial = stream.tell()
        count, offset = _directory(stream)
        with zipfile.ZipFile(stream) as archive:
            path = _descriptor(archive, count, offset)
            text = _read(archive, path)
            loader = _DESCRIPTORS[path]
            if path.endswith(".json") or path == _LEGACY:
                doc = json.loads(text, object_pairs_hook=_object, parse_constant=_invalid_constant)
                if path == _LEGACY:
                    minecraft, mods = _legacy_forge(doc)
                else:
                    _require(isinstance(doc, dict))
                    if loader == "pack":
                        return _pack(doc)
                    loader, minecraft, mods = _fabric(doc)
            else:
                loader, minecraft, mods = _forge(tomllib.loads(text), loader)
            if any(not mod["version"] for mod in mods):
                fallback = _manifest_version(archive)
                for mod in mods:
                    mod["version"] = mod["version"] or fallback
            result = dict(
                kind="mod", loader=loader, minecraft=minecraft, mods=mods, count=len(mods)
            )
            if path == _LEGACY:
                result["legacy"] = True
            return result
    except _Unsupported:
        raise
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        OverflowError,
        RecursionError,
        EOFError,
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        RuntimeError,
        struct.error,
        zlib.error,
    ):
        raise ValueError(
            "Could not read this mod or modpack. Choose a supported archive."
        ) from None
    finally:
        if initial is not None:
            try:
                stream.seek(initial)
            except (ValueError, OSError):
                pass
