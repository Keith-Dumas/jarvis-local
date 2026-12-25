"""Read-only Linux health flags for the local app and an enrolled worker.

Keep this file standalone. The worker loads the same standard-library code.
None means that the indicator was unavailable, not that the check passed.
"""

from __future__ import annotations

import os
import selectors
import stat
import subprocess
import time
from pathlib import Path

_APPARMOR = Path("/sys/module/apparmor/parameters/enabled")
_APT_STAMP = Path("/var/lib/apt/periodic/update-success-stamp")
_DEBIAN = Path("/etc/debian_version")
_RUN = Path("/run")
_UFW = ("/usr/sbin/ufw", "status")
_FAILED = (
    "/usr/bin/systemctl",
    "--system",
    "--no-pager",
    "--no-ask-password",
    "show",
    "--property=NFailedUnits",
    "--value",
)
_TIMEOUT = 0.85
_MAX_OUTPUT = 64 * 1024

_FLAGS = ("apparmor_enabled", "ufw_active", "reboot_required")
_LIMITS = {"apt_lists_age_days": 36500, "failed_units": 1_000_000, "root_used_pct": 100}
_KEYS = (*_FLAGS, *_LIMITS)
_INVALID = "Invalid device health indicators."


def validate(data: object) -> dict[str, bool | int | None]:
    """Accept only a complete, bounded schema. Never echo rejected input."""
    if (
        type(data) is not dict
        or len(data) != len(_KEYS)
        or any(type(key) is not str or key not in _KEYS for key in data)
    ):
        raise ValueError(_INVALID)
    clean = {}
    for key in _KEYS:
        value = data[key]
        if value is not None:
            if key in _FLAGS:
                if type(value) is not bool:
                    raise ValueError(_INVALID)
            elif type(value) is not int or not 0 <= value <= _LIMITS[key]:
                raise ValueError(_INVALID)
        clean[key] = value
    return clean


def _first_line(command: tuple[str, ...]) -> bytes | None:
    """Discard the rule table. Only the first status line of a successful call matters."""
    if command not in (_UFW, _FAILED):
        raise ValueError("Unknown local status check.")
    deadline = time.monotonic() + _TIMEOUT
    try:
        with subprocess.Popen(
            command,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "SYSTEMD_COLORS": "0"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as proc:
            try:
                size, line = 0, b""
                with selectors.DefaultSelector() as poll:
                    for pipe in (proc.stdout, proc.stderr):
                        poll.register(pipe, selectors.EVENT_READ)
                    while poll.get_map():
                        left = deadline - time.monotonic()
                        if left <= 0:
                            return None
                        for key, _ in poll.select(left):
                            chunk = os.read(key.fd, 4096)
                            if not chunk:
                                poll.unregister(key.fd)
                                continue
                            size += len(chunk)
                            if key.fileobj is proc.stderr or size > _MAX_OUTPUT:
                                return None
                            if b"\n" not in line:
                                line += chunk[:64]
                                if len(line) >= 64 and b"\n" not in line:
                                    return None
                if proc.wait(timeout=max(0, deadline - time.monotonic())) != 0:
                    return None
                value, end, _ = line.partition(b"\n")
                if command == _FAILED and size != len(value) + len(end):
                    return None
                return value
            finally:
                if proc.poll() is None:
                    proc.kill()
    except (OSError, subprocess.SubprocessError):
        return None


def _apparmor() -> bool | None:
    # Kernel flag only. It does not imply a profile is enforced for every app.
    try:
        fd = os.open(_APPARMOR, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb", buffering=0) as stream:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                flag = stream.read(8).removesuffix(b"\n")
                return {b"Y": True, b"N": False}.get(flag)
    except OSError:
        pass
    return None


def _reboot() -> bool | None:
    # Only interpret absence on systems using the Debian reboot hint convention.
    try:
        if not stat.S_ISREG(_DEBIAN.lstat().st_mode) or not stat.S_ISDIR(_RUN.lstat().st_mode):
            return None
        try:
            marker = (_RUN / "reboot-required").lstat()
        except FileNotFoundError:
            return False
        return True if stat.S_ISREG(marker.st_mode) else None
    except OSError:
        return None


def _apt_age() -> int | None:
    # Post-Invoke-Success timestamp, not the age of installed security updates.
    try:
        marker = _APT_STAMP.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(marker.st_mode):
        return None
    days = (time.time_ns() - marker.st_mtime_ns) // 86_400_000_000_000
    return days if 0 <= days <= _LIMITS["apt_lists_age_days"] else None


def _disk() -> int | None:
    try:
        fs = os.statvfs("/")
    except OSError:
        return None
    # Count reserved blocks as unavailable to ordinary users.
    if fs.f_blocks > 0 and 0 <= fs.f_bavail <= fs.f_blocks:
        return round(100 * (fs.f_blocks - fs.f_bavail) / fs.f_blocks)
    return None


def collect() -> dict[str, bool | int | None]:
    """Read the local host only. No discovery, network requests or privileged retry."""
    ufw = {b"Status: active": True, b"Status: inactive": False}.get(_first_line(_UFW))
    count = _first_line(_FAILED) or b""
    failed = int(count) if len(count) <= 7 and count.isdigit() else None
    if failed is not None and failed > _LIMITS["failed_units"]:
        failed = None
    return validate(
        dict(
            apparmor_enabled=_apparmor(),
            ufw_active=ufw,
            reboot_required=_reboot(),
            apt_lists_age_days=_apt_age(),
            failed_units=failed,
            root_used_pct=_disk(),
        )
    )
