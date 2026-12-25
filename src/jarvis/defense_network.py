"""Operator-only control of NetworkManager's local networking switch.

This flag only covers NetworkManager-managed interfaces. It cannot attest to
connectivity, coverage of other interfaces or the safety of a remote network.
"""

from __future__ import annotations

import subprocess
import threading

_QUERY = ("/usr/bin/nmcli", "-t", "--wait", "1")
_STATUS = (*_QUERY, "networking")
_PERMISSIONS = (*_QUERY, "-f", "PERMISSION,VALUE", "general", "permissions")
_PERMISSION = b"org.freedesktop.NetworkManager.enable-disable-network:"
_CHANGE = ("/usr/bin/nmcli", "-t", "--wait", "3", "networking")
_LOCK = threading.Lock()


def _run(command: tuple[str, ...], timeout: float = 1.5) -> bytes | None:
    try:
        result = subprocess.run(
            command,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    # The queries return a single flag and a small fixed policy table.
    if result.returncode or result.stderr or len(result.stdout) > 8192:
        return None
    return result.stdout


def status() -> dict[str, bool | None]:
    """Read the local flag and explicit noninteractive permission, without probing a host."""
    raw = _run(_STATUS)
    enabled = {b"enabled": True, b"disabled": False}.get(raw.removesuffix(b"\n") if raw else raw)
    if enabled is None:
        return {"enabled": None, "permitted": False}
    raw = _run(_PERMISSIONS) or b""
    matches = [line for line in raw.splitlines() if line.startswith(_PERMISSION)]
    return {"enabled": enabled, "permitted": matches == [_PERMISSION + b"yes"]}


def set_enabled(enabled: bool) -> dict[str, bool | None]:
    """Apply one separately confirmed action. Never request elevation or attempt rollback."""
    if type(enabled) is not bool:
        raise ValueError("Choose whether to enable networking.")
    if not _LOCK.acquire(blocking=False):
        raise ValueError("A network change is already in progress.")
    try:
        before = status()
        if before["enabled"] is None or not before["permitted"]:
            raise ValueError("Network control is unavailable. Use the computer’s network settings.")
        if before["enabled"] is enabled:
            return before
        result = _run((*_CHANGE, "on" if enabled else "off"), timeout=4)
        after = status()
        if result is None or after["enabled"] is not enabled:
            raise ValueError("Network change unconfirmed. Check the computer’s network settings.")
        return after
    finally:
        _LOCK.release()
