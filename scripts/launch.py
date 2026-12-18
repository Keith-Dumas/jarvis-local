"""Open the local workspace, preferring the installed per-user JARVIS service."""

import fcntl
import http.client
import json
import os
import re
import stat
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from urllib.parse import quote

from jarvis.cli import main
from jarvis.config import Settings

HOST, PORT = "127.0.0.1", 8765
BOOT_SECONDS = 20
TOKEN_ERROR = "Check that your JARVIS web-token is a private file owned by your account."
SERVER_ERROR = "Could not verify JARVIS on port 8765. Check which application is using that port."


class LaunchError(Exception):
    """A message safe to show on the desktop, without response data or keys."""


def read_token(home):
    try:
        fd = os.open(home / "web-token", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None  # Normal before the first start.
    except OSError:
        raise LaunchError(TOKEN_ERROR) from None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_mode & 0o077
        ):
            raise LaunchError(TOKEN_ERROR)
        raw = os.read(fd, 258)
    finally:
        os.close(fd)
    if len(raw) != info.st_size or not re.fullmatch(rb"[A-Za-z0-9_-]{32,256}\n?", raw):
        raise LaunchError(TOKEN_ERROR)
    return raw.rstrip(b"\n").decode("ascii")


def status(token=None, *, timeout=2):
    # Direct loopback only. Do not use proxy settings or follow redirects.
    headers = {"Authorization": "Bearer " + token} if token else {}
    connection = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        connection.request("GET", "/api/status", headers=headers)
        response = connection.getresponse()
        if response.getheader("Server", "").partition(" ")[0] != "JarvisLocal":
            raise LaunchError(SERVER_ERROR)
        if token and response.status == 403:
            raise LaunchError("JARVIS rejected the access key. Check your selected JARVIS home.")
        if response.status != (200 if token else 403):
            raise LaunchError(SERVER_ERROR)
        limit = 1024 * 1024 if token else 1024
        data = response.read(limit + 1)
        if len(data) > limit:
            raise LaunchError(SERVER_ERROR)
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            raise LaunchError(SERVER_ERROR) from None
        if not isinstance(body, dict) or (
            not token and body != {"error": "Authentication required"}
        ):
            raise LaunchError(SERVER_ERROR)
        return body
    finally:
        connection.close()


def start_service(home):
    """Return False only for an unmanaged installation."""
    if home != (Path.home() / ".local/share/jarvis").resolve():
        return False
    command = ["systemctl", "--user"]
    try:
        result = subprocess.run(
            [*command, "show", "--property=LoadState", "--value", "jarvis.service"],
            capture_output=True,
            env={**os.environ, "LC_ALL": "C"},
            text=True,
            timeout=4,
        )
    except FileNotFoundError:
        return False
    state = result.stdout.strip()
    if state == "not-found" or (
        result.returncode and re.search(r"connect to (?:user scope )?bus", result.stderr)
    ):
        return False
    if result.returncode or state != "loaded":
        raise LaunchError("Check that the JARVIS user service is installed and unmasked.")
    result = subprocess.run([*command, "start", "jarvis.service"], capture_output=True, timeout=8)
    if result.returncode:
        raise LaunchError("The JARVIS user service could not start. Check its service log.")
    return True


def wait_for_service():
    deadline = time.monotonic() + BOOT_SECONDS
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            status(timeout=min(2, remaining))
            return
        except (ConnectionError, TimeoutError):
            time.sleep(min(0.25, remaining))
    raise LaunchError("JARVIS is still starting. Wait a moment and open JARVIS Local again.")


def serve_in_terminal(home):
    # An unmanaged first launch may spend several seconds initializing its DB.
    # Serialize desktop clicks without overwriting an existing lock or token.
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LaunchError("JARVIS is already starting. Try opening it again shortly.") from None
        try:
            main(["serve", "--open"])
        except SystemExit as exc:
            if exc.code:
                raise LaunchError(
                    "JARVIS could not start. Check your local configuration."
                ) from None
    finally:
        os.close(fd)


def launch():
    settings = Settings.from_env()
    try:
        status()
    except ConnectionRefusedError:
        # A timeout or a malformed response could be a busy process on the
        # same port. Only an explicit refusal allows a start attempt.
        read_token(settings.home)
        if not start_service(settings.home):
            return serve_in_terminal(settings.home)
        wait_for_service()

    token = read_token(settings.home)
    if not token:
        raise LaunchError(TOKEN_ERROR)
    # The server can spend up to three seconds checking model availability.
    info = status(token, timeout=6)
    version = info.get("version")
    if not isinstance(version, str) or not version.strip():
        raise LaunchError(SERVER_ERROR)
    if info.get("workspace") != str(settings.workspace):
        raise LaunchError("A different JARVIS workspace is running. Check your launcher settings.")
    if not webbrowser.open(f"http://{HOST}:{PORT}/#token=" + quote(token, safe="")):
        raise LaunchError("Choose a default web browser and open JARVIS Local again.")


def show_error(message):
    print(message, file=sys.stderr)
    for command in (
        ["zenity", "--error", "--no-markup", "--title=JARVIS Local", "--text", message],
        ["notify-send", "JARVIS Local", message],
    ):
        try:
            subprocess.run(command, capture_output=True, check=True, timeout=60)
            return
        except (OSError, subprocess.SubprocessError):
            continue


def desktop():
    try:
        launch()
        return 0
    except LaunchError as exc:
        show_error(str(exc))
    except (TimeoutError, subprocess.TimeoutExpired):
        show_error("JARVIS took too long to respond. Wait a moment and open JARVIS Local again.")
    except (OSError, ValueError, http.client.HTTPException, webbrowser.Error):
        show_error("JARVIS could not open. Check your local service, configuration and browser.")
    return 1


if __name__ == "__main__":
    raise SystemExit(desktop())
