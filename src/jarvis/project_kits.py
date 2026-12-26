"""Fresh copies of fixed, offline project starters in the owner's workspace."""

import os
import secrets
import stat
import subprocess
from contextlib import ExitStack, suppress
from pathlib import Path

from .inbox_organizer import no_replace
from .workspace import Workspace

_TEMPLATES = {
    "mod": ("Fabric", ("HelloMod.java", "fabric.mod.json", "hello-fabric.jar", "README.md")),
    "scene": ("Dusk-Grove", ("Grove.obj", "Grove.blend", "README.md")),
}
_LIMIT = 2 * 1024 * 1024


def _root():
    return Path.home() / ".local/share/jarvis-kits"


def _installed(path, *, directory=False, maximum=None):
    info = path.lstat()
    if (
        path.resolve(strict=True) != path
        or info.st_uid != os.getuid()
        or info.st_mode & 0o022
        or not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
        or (not directory and (info.st_nlink != 1 or info.st_size == 0))
        or (maximum is not None and info.st_size > maximum)
    ):
        raise PermissionError("Check the installed starter files.")
    return path


def _blender():
    root = _installed(_root(), directory=True)
    binary = _installed(_installed(root / "blender-5.2.6", directory=True) / "blender")
    if not os.access(binary, os.X_OK):
        raise PermissionError("Check the installed Blender executable.")
    return binary


def _sources(kind):
    root = _installed(_root(), directory=True)
    source = _installed(_installed(root / "starters", directory=True) / kind, directory=True)
    return {name: _installed(source / name, maximum=_LIMIT) for name in _TEMPLATES[kind][1]}


def _matches(directory, name, fd, ctime=None):
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    return os.path.samestat(os.fstat(fd), info) and (ctime is None or ctime == info.st_ctime_ns)


def _publish(files, folder, data):
    """Stage a complete project out of view, then publish without replacing a path."""
    stage = ".jarvis-kit-" + secrets.token_hex(16)
    with files.opened(".", os.O_DIRECTORY) as root:
        os.mkdir(stage, 0o700, dir_fd=root)
        original = os.stat(stage, dir_fd=root, follow_symlinks=False)
        with files.opened(stage, os.O_DIRECTORY) as target, ExitStack() as handles:
            if not os.path.samestat(original, os.fstat(target)):
                raise ValueError("Workspace changed. Try again.")
            created = {}
            try:
                if not _matches(root, stage, target):
                    raise ValueError("Workspace changed. Try again.")
                for name, contents in data.items():
                    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                    fd = os.open(name, flags, 0o600, dir_fd=target)
                    # Pin all file identities until commit or cleanup, including
                    # the file being written if a write fails partway through.
                    handles.callback(os.close, fd)
                    try:
                        if os.write(fd, contents) != len(contents):
                            raise ValueError("Incomplete starter copy. Check free space.")
                    finally:
                        created[name] = fd, os.fstat(fd).st_ctime_ns
                    os.fsync(fd)
                os.fsync(target)
                with files.opened(".", os.O_DIRECTORY) as current:
                    if (
                        not os.path.samestat(os.fstat(root), os.fstat(current))
                        or not _matches(root, stage, target)
                        or set(os.listdir(target)) != set(data)
                        or any(not _matches(target, n, *stamp) for n, stamp in created.items())
                    ):
                        raise ValueError("Workspace changed. Try again.")
                    try:
                        no_replace(root, stage, root, folder)
                    except FileExistsError:
                        raise ValueError(
                            "That project already exists. Try again for a new copy."
                        ) from None
                    except OSError:
                        with suppress(OSError):
                            if _matches(root, folder, target):
                                raise ValueError(
                                    f"{folder} was created but could not be synced. Check My builds."
                                ) from None
                        raise
            except Exception:
                # Never recurse or remove the final destination. A directory
                # sync may fail after the atomic rename already succeeded.
                with suppress(OSError):
                    if _matches(root, stage, target):
                        for name, stamp in created.items():
                            with suppress(OSError):
                                if _matches(target, name, *stamp):
                                    os.unlink(name, dir_fd=target)
                        if _matches(root, stage, target):
                            os.rmdir(stage, dir_fd=root)
                raise


def _copy(files, kind):
    if not isinstance(kind, str) or kind not in _TEMPLATES:
        raise ValueError("Choose a mod or a 3D scene.")
    prefix, names = _TEMPLATES[kind]
    sources = _sources(kind)
    source = Workspace(next(iter(sources.values())).parent)
    data = {}
    for name in names:
        with source.opened(name) as fd:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o022
                or not 0 < info.st_size <= _LIMIT
            ):
                raise ValueError("Check the installed starter files.")
            with os.fdopen(os.dup(fd), "rb") as stream:
                data[name] = stream.read(_LIMIT + 1)
            if len(data[name]) != info.st_size or os.fstat(fd).st_ctime_ns != info.st_ctime_ns:
                raise ValueError("Starter files changed. Try again.")
    folder = prefix + "-" + secrets.token_hex(4)
    _publish(files, folder, data)
    return {"folder": folder, "entry": folder + "/" + names[0]}


def action(files, action, body):
    if action == "kits":
        result = {}
        for key in (*_TEMPLATES, "blender"):
            try:
                _blender() if key == "blender" else _sources(key)
                result[key] = True
            except OSError:
                result[key] = False
        return result
    if action == "kit":
        return _copy(files, body["kind"])
    if action == "scene-export":
        from .scene_export import export

        return export(files, body["folder"], body["source"], body["preset"])
    if action != "blender":
        raise ValueError("Unknown project action.")
    # Do not execute a workspace file or accept any command arguments from the client.
    subprocess.run(
        [
            "/usr/bin/systemd-run",
            "--user",
            "--quiet",
            "--collect",
            "--property=StandardOutput=null",
            "--property=StandardError=null",
            str(_blender()),
            "--offline-mode",
            "--factory-startup",
            "--disable-autoexec",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=5,
    )
    return {"ok": True}
