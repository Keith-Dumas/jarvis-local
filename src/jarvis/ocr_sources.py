"""Copy exactly one retained member to a disposable file; never extract paths."""

import hashlib
import os
import stat
import struct
import tarfile
import time
import zipfile

from .importers.archives import MAX_ENTRIES, MAX_EXPANDED, MAX_MEMBER, safe_name
from .library_backup import original_id, original_stream
from .streaming import Cancelled

MAX_INPUT = 100 * 1024**2


def copy_source(originals, batch, member, expected_hash, destination, cancel):
    original_id(batch["id"])
    original_id(expected_hash)
    member = safe_name(member)
    deadline = time.monotonic() + 90

    def check():
        if cancel.is_set():
            raise Cancelled("Extraction paused or cancelled")
        if time.monotonic() > deadline:
            raise ValueError(
                "Reading the source archive exceeded 90 seconds; import the selected file separately"
            )

    class CheckedReader:
        def __init__(self, stream):
            self.stream = stream

        def read(self, size=-1):
            check()
            return self.stream.read(size)

        def __getattr__(self, key):
            return getattr(self.stream, key)

    def copy(stream, size):
        if size > MAX_INPUT:
            raise ValueError("OCR source exceeds 100 MiB; split it into smaller files")
        total, digest = 0, hashlib.sha256()
        with destination.open("xb") as target:
            os.fchmod(target.fileno(), 0o600)
            while block := stream.read(1024**2):
                check()
                total += len(block)
                if total > size or total > MAX_INPUT:
                    raise ValueError("Source exceeds its declared size")
                digest.update(block)
                target.write(block)
        if total != size or digest.hexdigest() != expected_hash:
            raise ValueError("Source failed checksum verification; original was not changed")

    with original_stream(originals / batch["id"]) as original:
        src = CheckedReader(original)
        lowered = batch["filename"].lower()
        if lowered.endswith(".zip"):
            src.seek(max(0, os.fstat(src.fileno()).st_size - 65557))
            tail = src.read()
            offset = tail.rfind(b"PK\x05\x06")
            if offset < 0 or len(tail) - offset < 22:
                raise ValueError("Invalid ZIP directory")
            _, disk, central_disk, on_disk, count, size, _, _ = struct.unpack(
                "<4s4H2LH", tail[offset : offset + 22]
            )
            if (
                disk
                or central_disk
                or on_disk != count
                or count > MAX_ENTRIES
                or size > 8 * 1024**2
            ):
                raise ValueError("Unsupported ZIP directory")
            src.seek(0)
            with zipfile.ZipFile(src) as archive:
                selected, seen, total = None, set(), 0
                for info in archive.infolist():
                    check()
                    name = safe_name(info.filename)
                    mode = stat.S_IFMT(info.external_attr >> 16)
                    if (
                        name in seen
                        or mode not in {0, stat.S_IFREG, stat.S_IFDIR}
                        or info.flag_bits & 1
                    ):
                        raise ValueError("Unsafe or duplicate ZIP member")
                    seen.add(name)
                    total += info.file_size
                    if (
                        total > MAX_EXPANDED
                        or info.file_size > MAX_MEMBER
                        or info.file_size > max(1024**2, info.compress_size * 1000)
                    ):
                        raise ValueError("ZIP exceeds extraction limits")
                    if name == member and not info.is_dir():
                        selected = info
                if selected is None:
                    raise ValueError("Source member is missing from retained original")
                with archive.open(selected) as stream:
                    copy(stream, selected.file_size)
        elif lowered.endswith((".tar", ".tar.gz", ".tgz")):
            with tarfile.open(fileobj=src, mode="r|*") as archive:
                seen, total, found = set(), 0, False
                for count, info in enumerate(archive, 1):
                    check()
                    if count > MAX_ENTRIES:
                        raise ValueError("TAR exceeds member limit")
                    if info.isdir() and info.name in {".", "./"}:
                        continue
                    name = safe_name(info.name)
                    if info.isdir():
                        continue
                    if name in seen or not info.isfile() or info.issparse():
                        raise ValueError("Unsafe or duplicate TAR member")
                    seen.add(name)
                    total += info.size
                    if total > MAX_EXPANDED or info.size > MAX_MEMBER:
                        raise ValueError("TAR exceeds extraction limits")
                    if name == member:
                        with archive.extractfile(info) as stream:
                            copy(stream, info.size)
                        found = True
                if not found:
                    raise ValueError("Source member is missing from retained original")
        else:
            if member != safe_name(batch["filename"]):
                raise ValueError("Source does not match retained file")
            copy(src, os.fstat(src.fileno()).st_size)
