"""Accept only the pinned two-part Qwen weights. Never run a submitted installer."""

import hashlib
import json
import os
import shutil
import stat
import tempfile
from contextlib import nullcontext
from pathlib import Path

from . import qwen4
from .inbox_organizer import no_replace
from .personal_learning import _sync
from .streaming import Cancelled

DROP = Path.home() / "JarvisModels"


def _runtime():
    return Path(os.environ.get("JARVIS_QWEN4_HOME", "~/.local/share/jarvis-qwen4")).expanduser()


def names(model):
    profile = qwen4.CHECKPOINTS[model]
    return [
        f"{profile.stem}-{i:05d}-of-{len(profile.shards):05d}.gguf"
        for i in range(1, len(profile.shards) + 1)
    ]


def ensure_folder(settings):
    for path in (settings.workspace, settings.inbox, settings.home, _runtime()):
        if DROP.is_relative_to(path.resolve()) or path.resolve().is_relative_to(DROP):
            raise ValueError(
                "Choose a separate model folder outside the inbox, workspace and data directory"
            )
    DROP.mkdir(mode=0o700, exist_ok=True)
    if (
        not DROP.is_dir()
        or DROP.resolve() != DROP
        or DROP.stat().st_uid != os.getuid()
        or DROP.stat().st_mode & 0o077
    ):
        raise ValueError("JarvisModels must be a private directory owned by you")


def _stamp(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns]


def inspect(model):
    """Stat exact filenames only. No model data or other files opened during polling."""
    profile = qwen4.CHECKPOINTS[model]
    needed = names(model)
    state = {"folder": str(DROP), "files": needed, "present": 0, "ready": False}
    if not DROP.exists():
        return state
    if (
        not DROP.is_dir()
        or DROP.resolve() != DROP
        or DROP.stat().st_uid != os.getuid()
        or DROP.stat().st_mode & 0o077
    ):
        raise ValueError("Check JarvisModels permissions. Only you should have access.")
    stamps = []
    for name, (size, _) in zip(needed, profile.shards, strict=True):
        try:
            info = (DROP / name).lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("Use regular model files owned by you. Links are blocked.")
        if info.st_size > size:
            raise ValueError("A model part is larger than the supported checkpoint")
        if info.st_size == size:
            stamps.append(_stamp(info))
    state.update(present=len(stamps), ready=len(stamps) == len(needed), stamps=stamps)
    return state


def _verify(folder, model, stamps, cancel, progress, stage=None):
    profile = qwen4.CHECKPOINTS[model]
    total = sum(size for size, _ in profile.shards)
    done = 0
    entries = []
    parent = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name, (size, digest), stamp in zip(names(model), profile.shards, stamps, strict=True):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as source:
                info = os.fstat(fd)
                if _stamp(info) != stamp or not stat.S_ISREG(info.st_mode) or info.st_size != size:
                    raise ValueError(
                        "A model part changed. Check the files and re-enable training."
                    )
                with (stage / name).open("xb") if stage else nullcontext() as output:
                    h = hashlib.sha256()
                    remaining = size
                    if output:
                        os.fchmod(output.fileno(), 0o600)
                    while remaining:
                        if cancel.is_set():
                            raise Cancelled("Model verification stopped")
                        block = source.read(min(4 * 1024 * 1024, remaining))
                        if not block:
                            raise ValueError("Model part is incomplete")
                        h.update(block)
                        if output:
                            output.write(block)
                        remaining -= len(block)
                        done += len(block)
                        if not remaining or done % (128 * 1024 * 1024) < len(block):
                            progress(
                                {"stage": "Verifying model files", "done": done, "total": total}
                            )
                    if h.hexdigest() != digest or _stamp(os.fstat(fd)) != stamp:
                        raise ValueError(
                            "Model SHA-256 or file identity mismatch. No training started."
                        )
                    if output:
                        output.flush()
                        os.fsync(output.fileno())
            entries.append(
                {"rfilename": f"{qwen4.QUANT}/{name}", "size": size, "lfs": {"sha256": digest}}
            )
    finally:
        os.close(parent)
    if [_stamp((folder / n).lstat()) for n in names(model)] != stamps:
        raise ValueError("A model part changed during verification. No training started.")
    return entries


def check_installed(model, stamps):
    assets = qwen4.assets(model)
    if assets:
        folder = assets[1].parent
        if (
            folder.resolve() == folder
            and [_stamp((folder / n).lstat()) for n in names(model)] == stamps
        ):
            return
    raise ValueError("Installed model changed after verification. No training started.")


def prepare(model, trigger, stamps, cancel, progress):
    """Recheck approved weights. Publish a missing installation atomically without replacing files."""
    profile = qwen4.CHECKPOINTS[model]
    assets = qwen4.assets(model)
    if trigger == "installed":
        if not assets:
            raise ValueError("This checkpoint is not installed")
        folder = assets[1].parent
        verified = [_stamp((folder / n).lstat()) for n in names(model)]
        check_installed(model, verified)
        _verify(folder, model, verified, cancel, progress)
        return verified
    if trigger != "drop" or not stamps or inspect(model).get("stamps") != stamps:
        raise ValueError("The dropped files changed. Check the model parts.")
    if assets:
        # A user may have dropped an already installed model. Don't create another 32 GB copy.
        _verify(DROP, model, stamps, cancel, progress)
        return prepare(model, "installed", None, cancel, progress)
    root = _runtime()
    runner = root / "runtime/llama-server"
    models = root / "models"
    if models.resolve() != models or not runner.is_file() or not os.access(runner, os.X_OK):
        raise ValueError("Install the trusted Qwen 4 runtime first")
    models.mkdir(mode=0o700, exist_ok=True)
    if os.path.lexists(models / profile.folder):
        raise ValueError("Existing model directory needs repair. No files were replaced.")
    if shutil.disk_usage(models).free < sum(size for size, _ in profile.shards) + 2**30:
        raise ValueError("Free enough space for a verified copy of the new model")
    with tempfile.TemporaryDirectory(dir=models, prefix=".checking-") as tmp:
        stage = Path(tmp) / "verified"
        stage.mkdir(mode=0o700)
        entries = _verify(DROP, model, stamps, cancel, progress, stage)
        marker = {
            "quant": qwen4.QUANT,
            "revision": profile.revision,
            "source": profile.source,
            "verified_files": entries,
        }
        with (stage / "provenance.json").open("x") as out:
            os.fchmod(out.fileno(), 0o600)
            json.dump(marker, out)
            out.flush()
            os.fsync(out.fileno())
        _sync(stage)
        verified = [_stamp((stage / n).lstat()) for n in names(model)]
        if cancel.is_set():
            raise Cancelled("Model installation stopped")
        src = os.open(tmp, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            dest = os.open(models, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                no_replace(src, "verified", dest, profile.folder)
            finally:
                os.close(dest)
        finally:
            os.close(src)
    check_installed(model, verified)
    return verified
