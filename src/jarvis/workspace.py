"""Linux descriptor-relative file access, with no symlinks or shared file inodes."""

from __future__ import annotations

import ctypes
import errno
import hashlib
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
            # openat2 rejects O_NONBLOCK on metadata-only O_PATH handles.
            if not flags & os.O_PATH:
                flags |= os.O_NONBLOCK
            how = OpenHow(flags | os.O_CLOEXEC | os.O_NOFOLLOW, 0, 0x0D)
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

    def same_mount_entry(self, path, info, device):
        """For mixed device numbers on OverlayFS, verify the inode through openat2."""
        if info.st_dev == device:
            return True
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return False
        try:
            with self.opened(str(path), os.O_PATH) as fd:
                st = os.fstat(fd)
                if not os.path.samestat(info, st):
                    return False
                if st.st_ctime_ns != info.st_ctime_ns:
                    return False
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    return False
            return True
        except OSError:
            return False

    def read(self, path: str, max_chars: int = 20000, *, versions: dict | None = None) -> dict:
        with self.opened(path) as fd:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("Path is not a regular file")
            # A continuation may replace exactly what was opened here. Keep the
            # descriptor identity on the host and avoid lossy text conversion.
            pinned = versions is not None
            with os.fdopen(
                os.dup(fd),
                "r",
                encoding="utf-8",
                errors="strict" if pinned else "replace",
                newline="" if pinned else None,
            ) as stream:
                content = stream.read(max_chars + 1)
            if pinned:
                if "\x00" in content:
                    raise ValueError("Only UTF-8 text files can be continued.")
                version = self._version(info)
                if self._version(os.fstat(fd)) != version:
                    raise PermissionError("The selected file changed while reading it.")
                if len(content) <= max_chars:
                    versions[self.relative(path)] = version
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

    @staticmethod
    def _version(info):
        if info is None:
            return None
        return (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size)

    def write_target(self, path, overwrite, *, preview_bytes=0):
        """Record the exact target before asking. Read text only for a local UI review."""
        if self.relative(path) == ".":
            raise ValueError("A file path is required")
        try:
            with self.opened(path, os.O_RDONLY if preview_bytes and overwrite else os.O_PATH) as fd:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise PermissionError("Overwrite requires a regular, non-hardlinked file")
                if not overwrite:
                    raise FileExistsError("File exists. Set overwrite=true to replace it.")
                version = self._version(info)
                data = None
                if preview_bytes and info.st_size <= preview_bytes:
                    with os.fdopen(os.dup(fd), "rb") as stream:
                        data = stream.read(preview_bytes + 1)
                    if len(data) != info.st_size or self._version(os.fstat(fd)) != version:
                        raise PermissionError("The destination changed. Review the current file.")
                return version, data
        except FileNotFoundError:
            return None, None

    def write(self, path: str, content: str, overwrite: bool = False, *, expected=None) -> dict:
        import fcntl

        relative = Path(self.relative(path))
        if relative == Path("."):
            raise ValueError("A file path is required")
        if expected is None:
            # Only a new file may require creating ancestors. A stale overwrite
            # must never re-create a directory removed while awaiting approval.
            parent = Path(".")
            for part in relative.parent.parts:
                with self.opened(str(parent), os.O_RDONLY | os.O_DIRECTORY) as fd:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                parent /= part
        with self.opened(str(relative.parent), os.O_RDONLY | os.O_DIRECTORY) as fd:
            # A nonblocking exclusive lock on this freshly opened directory fd
            # serialises every commit and final revision validation. A blocked
            # writer can never slip past os.replace with a stale expectation.
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                if error.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                    raise PermissionError(
                        "Another write is committing this directory. Retry the edit."
                    ) from error
                raise
            try:
                info = os.stat(relative.name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                info = None
            if expected is not None and self._version(info) != expected:
                raise PermissionError(
                    "The destination changed after preview. Review the current file."
                )
            preserve_owner_execution = False
            if info is not None:
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise PermissionError("Overwrite requires a regular, non-hardlinked file")
                if not overwrite:
                    raise FileExistsError("File exists; set overwrite=true to replace it")
                preserve_owner_execution = info.st_uid == os.geteuid() and bool(
                    info.st_mode & stat.S_IXUSR
                )
            temporary = ".jarvis-write-" + uuid.uuid4().hex
            newfd = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
            )
            published = False
            try:
                with os.fdopen(newfd, "w", encoding="utf-8", closefd=False) as stream:
                    stream.write(content)
                    stream.flush()
                    if preserve_owner_execution:
                        # Restore owner execution on the open descriptor only;
                        # 0o700 never copies special, group, or world bits.
                        os.fchmod(stream.fileno(), 0o700)
                    # Capture the descriptor state while the fd is still open,
                    # before fsync, so any later swap is detected.
                    written = os.fstat(stream.fileno())
                    os.fsync(stream.fileno())
                with self.opened(str(relative.parent), os.O_RDONLY | os.O_DIRECTORY) as current:
                    if os.fstat(current).st_ino != os.fstat(fd).st_ino:
                        raise PermissionError("Destination directory changed during write")
                # The temporary name must still denote the exact single-link inode
                # and version written above. This is checked against the saved
                # descriptor state BEFORE fsync so a swap during fsync is caught.
                fresh = os.stat(temporary, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(fresh.st_mode) or fresh.st_nlink != 1:
                    raise PermissionError("Temporary file was replaced during the write")
                if self._version(fresh) != self._version(written):
                    raise PermissionError("Temporary file was replaced during the write")
                if overwrite and info is not None:
                    # Recheck the destination against the captured info before
                    # replacing it, so a concurrent change is caught.
                    last = os.stat(relative.name, dir_fd=fd, follow_symlinks=False)
                    if self._version(last) != self._version(info):
                        raise PermissionError("The destination changed during the write.")
                    os.replace(temporary, relative.name, src_dir_fd=fd, dst_dir_fd=fd)
                else:
                    # renameat2(RENAME_NOREPLACE) publishes the new file atomically
                    # and absolutely never replaces an existing entry, so a create
                    # race cannot clobber a concurrent writer's file.
                    libc = ctypes.CDLL(None, use_errno=True)
                    renameat2 = getattr(libc, "renameat2", None)
                    if renameat2 is None:
                        raise PermissionError("Atomic create is unsupported on this filesystem.")
                    renameat2.argtypes = [
                        ctypes.c_int,
                        ctypes.c_char_p,
                        ctypes.c_int,
                        ctypes.c_char_p,
                        ctypes.c_uint,
                    ]
                    renameat2.restype = ctypes.c_int
                    ctypes.set_errno(0)
                    result = renameat2(
                        fd,
                        os.fsencode(temporary),
                        fd,
                        os.fsencode(relative.name),
                        1,  # RENAME_NOREPLACE
                    )
                    if result != 0:
                        failure = ctypes.get_errno()
                        if failure == errno.EEXIST:
                            raise FileExistsError("File exists; set overwrite=true to replace it")
                        if failure in (errno.EINVAL, errno.EXDEV, errno.ENOSYS, errno.EOPNOTSUPP):
                            raise PermissionError(
                                "Atomic create is unsupported on this filesystem."
                            )
                        raise OSError(failure, os.strerror(failure), relative.name)
                published = True
                os.fsync(fd)
            finally:
                try:
                    if not published:
                        try:
                            fresh = os.stat(temporary, dir_fd=fd, follow_symlinks=False)
                        except FileNotFoundError:
                            pass
                        else:
                            if stat.S_ISREG(fresh.st_mode) and os.path.samestat(
                                fresh, os.fstat(newfd)
                            ):
                                os.unlink(temporary, dir_fd=fd)
                finally:
                    os.close(newfd)
        return {"path": str(relative), "characters": len(content)}

    @staticmethod
    def _exists(fd, name):
        try:
            os.stat(name, dir_fd=fd, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False

    def snapshot(self, destination: Path, *, expected_files: dict[str, str] | None = None) -> None:
        """Check the exact bytes copied for a build, including edits during approval."""
        pending = dict(expected_files or {})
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
                    expected = pending.pop(entry["path"], None)
                    if expected is not None and hashlib.sha256(data).hexdigest() != expected:
                        raise ValueError(
                            "A saved file changed before the check. Review the new version."
                        )
                    target.write_bytes(data)
            # Symlinks are deliberately absent from command snapshots.
        if pending:
            raise ValueError("A saved file is missing from the snapshot. Review the workspace.")
