"""Linux descriptor-relative file access, with no symlinks or shared file inodes."""

from __future__ import annotations

import ctypes
import errno
import os
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path


class OpenHow(ctypes.Structure):
    _fields_ = [("flags", ctypes.c_uint64), ("mode", ctypes.c_uint64), ("resolve", ctypes.c_uint64)]


class Workspace:
    def __init__(self, root: Path):
        self.root = root.resolve()

    def relative(self, path: str) -> str:
        if "\x00" in path or ".." in Path(path).parts:
            raise PermissionError("Path escapes the configured JARVIS workspace")
        value = Path(path)
        if value.is_absolute():
            try:
                value = value.relative_to(self.root)
            except ValueError as exc:
                raise PermissionError("Path escapes the configured JARVIS workspace") from exc
        return str(value)

    @contextmanager
    def opened(self, path: str, flags: int = os.O_RDONLY):
        relative = self.relative(path)
        root = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        fd = -1
        try:
            # openat2: RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_XDEV.
            how = OpenHow(flags | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, 0, 0x0D)
            libc = ctypes.CDLL(None, use_errno=True)
            fd = libc.syscall(437, root, relative.encode(), ctypes.byref(how), ctypes.sizeof(how))
            if fd < 0:
                error = ctypes.get_errno()
                if error == errno.ENOSYS:
                    raise PermissionError("Safe file tools require Linux openat2 support")
                if error in {errno.EXDEV, errno.ELOOP}:
                    raise PermissionError("Path escapes workspace or uses a symlink/mount")
                raise OSError(error, os.strerror(error), relative)
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
                raise PermissionError("Hardlinked files are blocked")
            if not stat.S_ISREG(info.st_mode) and not stat.S_ISDIR(info.st_mode):
                raise PermissionError("Only regular files and directories are allowed")
            yield fd
        finally:
            if fd >= 0:
                os.close(fd)
            os.close(root)

    def read(self, path: str, max_chars: int = 20000) -> dict:
        with self.opened(path) as fd:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("Path is not a regular file")
            with os.fdopen(os.dup(fd), "r", encoding="utf-8", errors="replace") as stream:
                content = stream.read(max_chars + 1)
        return {
            "path": self.relative(path),
            "content": content[:max_chars],
            "truncated": len(content) > max_chars,
        }

    def entries(
        self, path: str = ".", recursive: bool = False, max_entries: int = 100
    ) -> list[dict]:
        base = self.relative(path)
        result = []
        pending = [base]
        while pending and len(result) < max_entries:
            directory = pending.pop()
            with (
                self.opened(directory, os.O_RDONLY | os.O_DIRECTORY) as fd,
                os.scandir(fd) as iterator,
            ):
                for entry in iterator:
                    relative = str(Path(directory) / entry.name)
                    info = entry.stat(follow_symlinks=False)
                    kind = (
                        "symlink"
                        if stat.S_ISLNK(info.st_mode)
                        else "directory"
                        if stat.S_ISDIR(info.st_mode)
                        else "file"
                    )
                    result.append({"path": relative, "type": kind})
                    if recursive and kind == "directory":
                        pending.append(relative)
                    if len(result) >= max_entries:
                        break
        return sorted(result, key=lambda item: item["path"])

    def write(self, path: str, content: str, overwrite: bool = False) -> dict:
        relative = Path(self.relative(path))
        if relative == Path("."):
            raise ValueError("A file path is required")
        # Reopen each ancestor beneath the workspace after creation.
        parent = Path(".")
        for part in relative.parent.parts:
            with self.opened(str(parent), os.O_RDONLY | os.O_DIRECTORY) as fd:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            parent /= part
        with self.opened(str(relative.parent), os.O_RDONLY | os.O_DIRECTORY) as fd:
            try:
                info = os.stat(relative.name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                info = None
            if info is not None:
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise PermissionError("Overwrite requires a regular, non-hardlinked file")
                if not overwrite:
                    raise FileExistsError("File exists; set overwrite=true to replace it")
            temporary = ".jarvis-write-" + uuid.uuid4().hex
            newfd = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
            )
            try:
                with os.fdopen(newfd, "w", encoding="utf-8") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                with self.opened(str(relative.parent), os.O_RDONLY | os.O_DIRECTORY) as current:
                    if os.fstat(current).st_ino != os.fstat(fd).st_ino:
                        raise PermissionError("Destination directory changed during write")
                if overwrite:
                    os.replace(temporary, relative.name, src_dir_fd=fd, dst_dir_fd=fd)
                else:
                    os.link(
                        temporary,
                        relative.name,
                        src_dir_fd=fd,
                        dst_dir_fd=fd,
                        follow_symlinks=False,
                    )
                os.fsync(fd)
            finally:
                os.unlink(temporary, dir_fd=fd) if self._exists(fd, temporary) else None
        return {"path": str(relative), "characters": len(content)}

    @staticmethod
    def _exists(fd, name):
        try:
            os.stat(name, dir_fd=fd, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False

    def snapshot(self, destination: Path) -> None:
        entries = self.entries(recursive=True, max_entries=2001)
        if len(entries) > 2000:
            raise ValueError(
                "Command workspace snapshot exceeds 2000 entries; use a smaller workspace"
            )
        total = 0
        for entry in entries:
            target = destination / entry["path"]
            if entry["type"] == "directory":
                target.mkdir(parents=True, exist_ok=True)
            elif entry["type"] == "file":
                target.parent.mkdir(parents=True, exist_ok=True)
                with self.opened(entry["path"]) as fd:
                    if os.fstat(fd).st_size > 5 * 1024**2:
                        raise ValueError("Command snapshot file exceeds 5 MiB")
                    data = os.read(fd, 5 * 1024**2 + 1)
                    total += len(data)
                    if len(data) > 5 * 1024**2 or total > 25 * 1024**2:
                        raise ValueError("Command snapshot exceeds 25 MiB")
                    target.write_bytes(data)
            # Symlinks are deliberately absent from command snapshots.
