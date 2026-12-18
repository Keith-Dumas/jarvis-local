"""Inspect bounded archives without extracting attacker-controlled paths."""

from __future__ import annotations

import hashlib
import io
import stat
import struct
import tarfile
import tempfile
import zipfile
from contextlib import contextmanager
from itertools import chain
from pathlib import Path, PurePosixPath

from ..inbox_images import IMAGE_SAMPLE, image_name, image_suffix, instagram_image_path
from ..ingestion import TEXT_EXTENSIONS

MAX_ENTRIES = 20000
MAX_EXPANDED = 8 * 1024**3
MAX_MEMBER = 1024**3
MAX_PARSE = 32 * 1024**2
PARSE_EXTENSIONS = TEXT_EXTENSIONS | {".htm", ".pdf"}


class SafeTarInfo(tarfile.TarInfo):
    """Bound auxiliary TAR headers before the standard reader materializes them."""

    def _proc_member(self, archive):
        if (
            self.type
            in {
                tarfile.XHDTYPE,
                tarfile.XGLTYPE,
                tarfile.GNUTYPE_LONGNAME,
                tarfile.GNUTYPE_LONGLINK,
                tarfile.SOLARIS_XHDTYPE,
            }
            and self.size > 1024**2
        ):
            raise ValueError("TAR metadata header exceeds 1 MiB")
        if self.type == tarfile.GNUTYPE_SPARSE or self.size < 0 or self.size > MAX_MEMBER:
            raise ValueError("TAR sparse files or excessive member sizes are blocked")
        return super()._proc_member(archive)


def safe_name(name):
    if not isinstance(name, str) or "\x00" in name or "\\" in name or len(name) > 2000:
        raise ValueError("Unsafe archive member name")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or not path.parts or ":" in path.parts[0]:
        raise ValueError("Archive contains an absolute or escaping path")
    return path.as_posix()


def _skip_member(name, skip_images):
    # Never sample Instagram conversation images, even on legacy/manual retries.
    return image_name(name) if skip_images else instagram_image_path(name)


def read_member(stream, name, size, stager=None, staging_dir=None, *, skip_images=False):
    if size > MAX_MEMBER:
        raise ValueError("Archive member exceeds 1 GiB")
    # The container has already validated all paths, link types and expansion limits.
    # A missing digest means an intentional skip. Do not allocate a sink or hash pixels.
    head = b""
    if skip_images:
        if image_name(name):
            return name, None, size, None, None
        head = stream.read(min(size, IMAGE_SAMPLE))
        if image_suffix(head):
            return name, None, size, None, None
    parse = PurePosixPath(name).suffix.lower() in PARSE_EXTENSIONS
    keep = parse and size <= MAX_PARSE
    data = io.BytesIO() if keep else None
    digest = hashlib.sha256()
    sink = stager.sink(name) if stager else None
    staged = None
    if staging_dir is not None and PurePosixPath(name).suffix.lower() == ".json":
        sink = tempfile.NamedTemporaryFile(dir=staging_dir, suffix=".json", delete=False)
        staged = Path(sink.name)
        data = None
    try:
        result = _read_stream(stream, name, size, data, digest, head, parse, keep, sink)
        return (name, staged, result[2], result[3], None) if staged else result
    finally:
        if sink is not None:
            sink.close()


def _read_stream(stream, name, size, data, digest, head, parse, keep, sink):
    total = 0
    for chunk in chain((head,), iter(lambda: stream.read(1024**2), b"")):
        total += len(chunk)
        if total > MAX_MEMBER or total > size:
            raise ValueError("Archive member exceeds declared size")
        digest.update(chunk)
        if sink is not None:
            sink.write(chunk)
        if data is not None:
            data.write(chunk)
    if total != size:
        raise ValueError("Archive member is truncated")
    return (
        name,
        data.getvalue() if data is not None else None,
        total,
        digest.hexdigest(),
        ("Text file exceeds 32 MiB; retained as attachment" if parse and not keep else None),
    )


@contextmanager
def checked_zip(path):
    # Bound the central-directory allocation before constructing ZipFile.
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 65557))
        tail = stream.read()
    offset = tail.rfind(b"PK\x05\x06")
    if offset < 0 or len(tail) - offset < 22:
        raise ValueError("ZIP end record is missing")
    _, disk, central_disk, on_disk, count, central_size, _, _ = struct.unpack(
        "<4s4H2LH", tail[offset : offset + 22]
    )
    if (
        tail[max(0, offset - 20) : offset].startswith(b"PK\x06\x07")
        or disk
        or central_disk
        or count == 65535
        or count > MAX_ENTRIES
        or central_size > 8 * 1024**2
        or on_disk != count
    ):
        raise ValueError("ZIP64, multi-volume, or oversized archive directory is unsupported")
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        seen = set()
        total = 0
        if len(infos) > MAX_ENTRIES:
            raise ValueError("Archive exceeds 20,000 entries")
        for info in infos:
            name = safe_name(info.filename)
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode) or (
                stat.S_IFMT(mode) and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))
            ):
                raise ValueError("Archive links and special files are blocked")
            if info.flag_bits & 1:
                raise ValueError("Encrypted ZIP files are unsupported")
            if name in seen:
                raise ValueError("Archive has duplicate member paths")
            seen.add(name)
            total += info.file_size
            if total > MAX_EXPANDED or info.file_size > MAX_MEMBER:
                raise ValueError("Archive exceeds extraction size limits")
            if info.file_size > max(1024**2, info.compress_size * 1000):
                raise ValueError("Archive has an excessive compression ratio")
        yield archive


def members(
    path: Path, original_name: str, stager=None, staging_dir=None, *, skip_images=False, private=()
):
    from ..inbox_classification import file_suffix

    lowered = original_name.lower()
    with path.open("rb") as stream:
        detected = file_suffix(path, stream.read(512))
    suffix = PurePosixPath(lowered).suffix
    if (
        lowered.endswith(".zip")
        or detected == ".zip"
        and suffix not in {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".epub"}
    ):
        with checked_zip(path) as archive:
            for info in archive.infolist():
                if not info.is_dir():
                    name = safe_name(info.filename)
                    if name.startswith(private) or _skip_member(name, skip_images):
                        yield name, None, info.file_size, None, None
                        continue
                    with archive.open(info) as stream:
                        yield read_member(
                            stream,
                            name,
                            info.file_size,
                            stager,
                            staging_dir,
                            skip_images=skip_images,
                        )
    elif detected == ".tar" or lowered.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")):
        with tarfile.open(path, mode="r|*", tarinfo=SafeTarInfo) as archive:
            seen = set()
            total = 0
            count = 0
            for info in archive:
                count += 1
                if info.isdir() and info.name in {".", "./"}:
                    continue
                name = safe_name(info.name)
                if count > MAX_ENTRIES:
                    raise ValueError("Archive exceeds 20,000 entries")
                if info.isdir():
                    continue
                if not info.isfile() or info.issparse():
                    raise ValueError("TAR links, sparse files, and special files are blocked")
                if name in seen:
                    raise ValueError("Archive has duplicate member paths")
                seen.add(name)
                total += info.size
                if total > MAX_EXPANDED or info.size > MAX_MEMBER:
                    raise ValueError("Archive exceeds extraction size limits")
                if name.startswith(private) or _skip_member(name, skip_images):
                    yield name, None, info.size, None, None
                    continue
                stream = archive.extractfile(info)
                if stream is None:
                    raise ValueError("Unreadable TAR member")
                with stream:
                    yield read_member(
                        stream, name, info.size, stager, staging_dir, skip_images=skip_images
                    )
    else:
        with path.open("rb") as stream:
            parse_name = original_name
            if detected in {".json", ".pdf"} and suffix != detected:
                parse_name += detected
            elif not detected and suffix in {"", ".bin", ".dat"}:
                sample = stream.read(8192)
                stream.seek(0)
                if (
                    sample
                    and b"\0" not in sample
                    and sample.decode("utf8", "replace").count("�") <= len(sample) // 200
                ):
                    parse_name += ".txt"
            yield read_member(
                stream,
                parse_name,
                path.stat().st_size,
                staging_dir=staging_dir,
                skip_images=skip_images,
            )
