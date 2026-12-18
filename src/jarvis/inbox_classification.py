"""Local file identification from bounded content samples and guarded archive headers."""

import bz2
import gzip
import lzma
import re
import tarfile

from .archive_privacy import public_members
from .importers.archives import (
    MAX_ENTRIES,
    MAX_EXPANDED,
    MAX_MEMBER,
    SafeTarInfo,
    checked_zip,
    safe_name,
)
from .inbox_images import IMAGE_SUFFIXES, image_suffix, instagram_image_path


def detected_suffix(head):
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return ".zip"
    if head[257:262] == b"ustar":
        return ".tar"
    if head.startswith(b"%PDF-"):
        return ".pdf"
    if image := image_suffix(head):
        return image
    if head.lstrip().startswith((b"{", b"[")):
        return ".json"
    return ""


def _tar_opener(head):
    if head.startswith(b"\x1f\x8b"):
        return gzip.open
    if head.startswith(b"BZh"):
        return bz2.open
    if head.startswith(b"\xfd7zXZ\x00"):
        return lzma.open
    return open


def file_suffix(path, head):
    suffix = detected_suffix(head)
    if suffix:
        return suffix
    # Inspect one decompressed header for renamed gzip TAR exports.
    if head.startswith(b"\x1f\x8b"):
        try:
            with gzip.open(path, "rb") as stream:
                if detected_suffix(stream.read(512)) == ".tar":
                    return ".tar"
        except (OSError, EOFError):
            pass
    return ""


def _source(sample):
    if b'"mapping"' in sample and (b'"message"' in sample or b'"current_node"' in sample):
        return "chatgpt"
    if (
        b'"messages"' in sample
        and b'"sender_name"' in sample
        and (b'"thread_path"' in sample or b'"participants"' in sample)
    ):
        return "instagram" if b"instagram" in sample else "meta"
    if (
        b"api.github.com/" in sample
        or b"github.com/" in sample
        and (b'"full_name"' in sample or b'"html_url"' in sample)
    ):
        return "github"
    return None


class _PreviewLimit(Exception):
    pass


class _LimitedReader:
    def __init__(self, stream):
        self.stream = stream
        self.remaining = 8 * 1024**2

    def read(self, size):
        if size > self.remaining:
            raise _PreviewLimit()
        block = self.stream.read(size)
        self.remaining -= len(block)
        return block


def _tar_preview(path, head):
    names = []
    total = 0
    opener = _tar_opener(head)
    seen = set()
    entries = 0
    try:
        with (
            opener(path, "rb") as source,
            tarfile.open(
                fileobj=_LimitedReader(source), mode="r|", bufsize=10240, tarinfo=SafeTarInfo
            ) as archive,
        ):
            for member in archive:
                entries += 1
                if entries > MAX_ENTRIES:
                    raise ValueError("Archive exceeds configured member limits")
                if member.isdir() and member.name in (".", "./"):
                    continue
                name = safe_name(member.name)
                if name in seen:
                    raise ValueError("Archive has duplicate member paths")
                seen.add(name)
                if member.isdir():
                    continue
                if member.size > MAX_MEMBER:
                    raise ValueError("Archive exceeds configured member limits")
                if not member.isdir() and (not member.isfile() or member.issparse()):
                    raise ValueError("Archive links and special files are blocked")
                total += member.size
                if total > MAX_EXPANDED:
                    raise ValueError("Archive exceeds expanded size limits")
                names.append(name)
    except _PreviewLimit:
        return names, False
    return names, True


def inspect_file(path, filename, *, private=()):
    with path.open("rb") as stream:
        head = stream.read(4)
        if not (filename.lower().endswith(".zip") or detected_suffix(head) == ".zip"):
            head += stream.read(65536 - len(head))
    suffix = file_suffix(path, head)
    name = filename.lower()
    names = []
    member_count = 0
    complete = True
    source = None
    if suffix == ".zip" or name.endswith(".zip"):
        with checked_zip(path) as archive:
            names = [info.filename for info in archive.infolist() if not info.is_dir()]
            member_count = len(names)
            names = public_members(names, private)
            # Scan a bounded sample of JSON bodies. Some exports use generic member names.
            json_names = [
                n
                for n in names
                if n.lower().endswith(".json") and not instagram_image_path(safe_name(n))
            ]
            for n in json_names[:4]:
                with archive.open(n) as member:
                    source = _source(member.read(65536).lower())
                if source:
                    break
        category = "archives"
    elif suffix == ".tar" or name.endswith((".tar", ".tgz", ".tar.gz", ".tar.bz2", ".tar.xz")):
        names, complete = _tar_preview(path, head)
        member_count = len(names)
        names = public_members(names, private)
        category = "archives"
    elif suffix.lstrip(".") in IMAGE_SUFFIXES:
        category = "photographs"
    elif suffix == ".pdf":
        category = "documents"
    elif suffix == ".json":
        source = _source(head.lower())
        category = "other"
        if source == "meta" and "instagram" in name:
            source = "instagram"
    elif (
        head and b"\0" not in head and head.decode("utf8", "replace").count("�") <= len(head) // 200
    ):
        category = "documents"
    else:
        category = "other"

    lowered = [n.lower() for n in names]
    if category == "archives":
        if any(re.search(r"(?:^|/)conversations(?:[-_]\d+)?\.json$", n) for n in lowered):
            source = source or "chatgpt"
        if ("instagram" in name or any("instagram" in n for n in lowered)) and any(
            "messages/" in n for n in lowered
        ):
            source = "instagram" if source in (None, "meta") else source
        if any(re.search(r"(?:^|/)(?:repositories|users)_\d+\.json$", n) for n in lowered) or (
            "github" in name and any(".git/" in n for n in lowered)
        ):
            source = source or "github"
        if any(n == "[content_types].xml" for n in lowered) and any(
            n.startswith(("word/", "xl/", "ppt/")) for n in lowered
        ):
            category = "documents"
    return {
        "category": source or category,
        "archive_members": member_count
        if complete
        and (
            suffix in (".zip", ".tar")
            or name.endswith((".zip", ".tgz", ".tar", ".tar.gz", ".tar.bz2", ".tar.xz"))
        )
        else None,
        "sample_members": names[:12],
        "archive_scan_complete": complete,
    }
