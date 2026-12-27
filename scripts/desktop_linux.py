#!/usr/bin/python3
"""Desktop launcher for JARVIS Local on Ubuntu 26.04."""

import fcntl
import http.client
import json
import os
import stat
import subprocess
import sys
import tempfile
import webbrowser
from pathlib import Path
from urllib.parse import quote

_root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(_root / d) for d in ("scripts", "src", "vendor")]

import launch  # noqa: E402
from launch import LaunchError, read_token, status, wait_for_service  # noqa: E402

from jarvis.config import Settings  # noqa: E402

_UNIT = "jarvis-desktop.service"
_CFG = Path.home() / ".config" / "jarvis-local" / "desktop.json"
_LABELS = ("Start at sign-in", "Scan JarvisInbox automatically")


def _systemctl(*args, timeout=8):
    r = subprocess.run(
        ["systemctl", "--user", *args],
        capture_output=True,
        timeout=timeout,
        text=True,
        env={**os.environ, "LC_ALL": "C"},
    )
    if r.returncode != 0 and args[0] not in ("show", "is-active"):
        raise LaunchError(f"systemctl {args[0]} failed")
    return r


def _load_prefs():
    try:
        fd = os.open(_CFG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if not info.st_uid == os.getuid() or info.st_mode & 0o077:
            return None
        if not stat.S_ISREG(info.st_mode):
            return None
        data = json.loads(os.read(fd, 4096))
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("autostart"), bool) or not isinstance(data.get("inbox"), bool):
        return None
    return data


def _save_prefs(autostart, inbox):
    _CFG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        dir=_CFG.parent,
        delete=False,
        prefix=".desktop-",
    ) as f:
        json.dump({"autostart": autostart, "inbox": inbox}, f)
        tmp = f.name
    os.chmod(tmp, 0o600)
    os.replace(tmp, _CFG)


def _zenity(*args, timeout=120):
    r = subprocess.run(
        ["zenity", "--title=JARVIS Local", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return r.stdout.strip() if r.returncode == 0 else None


def _settings_dialog(autostart, inbox):
    out = _zenity(
        "--list",
        "--checklist",
        "--column=Use",
        "--column=Options",
        "--print-column=2",
        "--separator=|",
        "--ok-label=Continue",
        "--cancel-label=Cancel",
        "--width=540",
        "--height=360",
        "--text=You can leave both off. Changes apply on the next start.",
        "TRUE" if autostart else "FALSE",
        _LABELS[0],
        "TRUE" if inbox else "FALSE",
        _LABELS[1],
    )
    if out is None:
        return None
    selected = out.split("|")
    return _LABELS[0] in selected, _LABELS[1] in selected


def _first_run():
    result = _settings_dialog(False, False)
    if result is None:
        sys.exit(0)
    return result


def _start_service():
    _systemctl("start", _UNIT)
    wait_for_service()


def _verify_and_open(settings):
    token = read_token(settings.home)
    if not token:
        raise LaunchError(launch.TOKEN_ERROR)
    info = status(token, timeout=6)
    version = info.get("version")
    if not isinstance(version, str) or not version.strip():
        raise LaunchError(launch.SERVER_ERROR)
    if info.get("workspace") != str(settings.workspace):
        raise LaunchError("A different JARVIS workspace is running.")
    url = f"http://{launch.HOST}:{launch.PORT}/#token=" + quote(token, safe="")
    if not webbrowser.open(url):
        raise LaunchError("Choose a default web browser and open JARVIS Local again.")


def _control():
    if os.getuid() == 0:
        print("Do not run as root.", file=sys.stderr)
        return 1
    settings = Settings.from_env()
    try:
        status()
    except ConnectionRefusedError:
        pass
    else:
        # Service already listening — verify and open.
        _verify_and_open(settings)
        return 0

    _guard_unit()

    # Fresh start path.
    read_token(settings.home)  # validates existing token file
    prefs = _load_prefs()
    if prefs is None:
        autostart, inbox = _first_run()
        _save_prefs(autostart, inbox)
    else:
        autostart = prefs.get("autostart", False)
        inbox = prefs.get("inbox", False)

    _systemctl("enable" if autostart else "disable", _UNIT)
    _start_service()
    _verify_and_open(settings)
    return 0


def _guard_unit():
    r = _systemctl("show", "--property=LoadState", "--value", "jarvis.service", timeout=4)
    if r.returncode == 0 and r.stdout.strip() == "loaded":
        raise LaunchError("Open JARVIS using your original installation first.")


def _settings():
    if os.getuid() == 0:
        print("Do not run as root.", file=sys.stderr)
        return 1
    _guard_unit()
    prefs = _load_prefs()
    autostart = prefs.get("autostart", False) if prefs else False
    inbox = prefs.get("inbox", False) if prefs else False
    result = _settings_dialog(autostart, inbox)
    if result is None:
        return 0
    autostart, inbox = result
    _save_prefs(autostart, inbox)
    _systemctl("enable" if autostart else "disable", _UNIT)
    return 0


def _stop():
    if os.getuid() == 0:
        print("Do not run as root.", file=sys.stderr)
        return 1
    answer = _zenity(
        "--question",
        "--text=Stop JARVIS Local? Any active work can stop.",
    )
    if answer is None:
        return 0
    _systemctl("stop", _UNIT, timeout=370)
    return 0


def _serve():
    _guard_unit()
    settings = Settings.from_env()
    home = settings.home
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        prefs = _load_prefs()
        os.environ["JARVIS_IMPORT_WATCH"] = "1" if (prefs and prefs.get("inbox") is True) else "0"
        from jarvis.cli import main as cli_main

        cli_main(["serve"])
    finally:
        os.close(fd)


def main():
    os.umask(0o077)
    if os.getuid() == 0:
        print("Do not run as root.", file=sys.stderr)
        return 1
    args = sys.argv[1:]
    if args == ["--serve"]:
        _serve()
        return 0
    elif args == ["--settings"]:
        return _settings()
    elif args == ["--stop"]:
        return _stop()
    elif not args:
        return _control()
    else:
        print("Usage: desktop_linux.py [--serve|--settings|--stop]", file=sys.stderr)
        return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except LaunchError as exc:
        print(str(exc), file=sys.stderr)
        try:
            subprocess.run(
                ["zenity", "--error", "--no-markup", "--title=JARVIS Local", "--text", str(exc)],
                capture_output=True,
                timeout=60,
            )
        except (OSError, subprocess.SubprocessError):
            pass
        raise SystemExit(1)
    except (TimeoutError, subprocess.TimeoutExpired):
        launch.show_error("JARVIS took too long to respond.")
        raise SystemExit(1)
    except (OSError, ValueError, http.client.HTTPException, webbrowser.Error):
        launch.show_error("JARVIS could not open. Check your local service and browser.")
        raise SystemExit(1)
