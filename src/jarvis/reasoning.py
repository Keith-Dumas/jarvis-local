"""One owner preference. Read it at inference time so warm models do not need reloading."""

import os
import stat
import tempfile
from pathlib import Path


def _path(home):
    if home is None:
        home = os.environ.get("JARVIS_HOME", "~/.local/share/jarvis")
    return Path(home).expanduser() / "reasoning-level"


def get_effort(home=None):
    """Use Low for fresh profiles and fail safely on unreadable settings."""
    try:
        with os.fdopen(
            os.open(_path(home), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        ) as f:
            info = os.fstat(f.fileno())
            if (
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and info.st_nlink == 1
                and f.read(6) == b"high\n"
            ):
                return "high"
    except OSError:
        pass
    return "low"


def save_effort(home, level):
    """Only an owner-authenticated request may replace the local preference."""
    if type(level) is not str or level not in ("low", "high"):
        raise ValueError("Choose Low or High reasoning.")
    dest = _path(home)
    try:
        with tempfile.NamedTemporaryFile(
            dir=dest.parent, prefix=".reasoning-", delete=False
        ) as tmp:
            try:
                tmp.write((level + "\n").encode("ascii"))
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, dest)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
    except OSError:
        raise ValueError("Could not save reasoning. Check the JARVIS settings folder.") from None
    return level
