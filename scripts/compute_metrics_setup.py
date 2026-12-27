#!/usr/bin/env python3
"""Update one enrolled PC's read-only telemetry without changing keys or grants."""

import argparse
import base64
import json
import os
import shlex
import stat
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from jarvis import compute_nodes as nodes  # noqa: E402

METRICS = PROJECT / "src/jarvis/compute_metrics.py"
INSTALLER = PROJECT / "deploy/compute/metrics_install.py"


def source(path):
    if path.resolve(strict=True) != path:
        raise ValueError("Unexpected Compute source path.")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o7122
            or info.st_nlink != 1
            or not 0 < info.st_size <= 65536
        ):
            raise ValueError(
                "Compute source files must be owner-controlled and protected against other writers."
            )
        raw = stream.read(65537)
        if len(raw) != info.st_size:
            raise ValueError("Compute source changed.")
    compile(raw, path.name, "exec")
    return raw


def run(registry, name):
    item, stamp = registry._read(name, with_stamp=True)
    if (item, stamp) not in registry._snapshots():
        raise ValueError("Choose an enrolled Compute PC.")
    code = source(INSTALLER).decode()
    payload = dict(source=base64.b64encode(source(METRICS)).decode())
    request = {"type": "telemetry"}
    if not item["enabled"]:
        from jarvis.compute_roles import telemetry_pair

        pair = telemetry_pair(registry.root, item)
        if not pair:
            raise ValueError("Paused or unverified PC. No telemetry update sent.")
        current, revision, token = nodes._load(registry.root, name)
        if current != item or revision != stamp:
            raise ValueError("Registration changed")
        payload.update(
            permit=dict(token=token, expires=item["expires"], profiles=item["profiles"]),
            role_token=pair.token,
            worker=base64.b64encode(source(INSTALLER.with_name("worker.py"))).decode(),
        )
        request = {"type": "ai_telemetry", "token": pair.token}
    else:
        payload["permit"] = nodes.grant(registry.root, item, stamp)
    pins = []
    if "quick_pin" in item:
        from jarvis.quick_pc import pin_options

        pins = pin_options(
            registry.root / "devices" / name / "known_hosts",
            item["target"],
            expected=item["quick_pin"],
        )
    # Only the fixed, standalone installer is in argv. The original permit stays on stdin.
    result = subprocess.run(
        [
            *nodes.SSH,
            *pins,
            *nodes.ssh_target(registry.root.parent, item["target"]),
            "/usr/bin/python3 -I -c " + shlex.quote(code),
        ],
        input=json.dumps(payload).encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=30,
    )
    if result.returncode or result.stdout.strip() != b"ok":
        raise ValueError("Update unconfirmed. Check the PC is idle and its files are unchanged.")
    from jarvis import compute_metrics

    try:
        if not registry._current(item, stamp):
            raise ValueError
        reply, _, _ = nodes.exchange(registry.root, item, request, threading.Event(), 6)
        if set(reply) != {"telemetry"} or not registry._current(item, stamp):
            raise ValueError
        compute_metrics.normalize(reply["telemetry"])
        # The dashboard accepts older workers, but an acknowledged update must
        # actually serve the new schema. A diskless system reports an empty list.
        if "drives" not in reply["telemetry"]:
            raise ValueError
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError, RecursionError):
        raise ValueError(
            "Telemetry installed but verification failed. Check the registration and restricted key."
        ) from None


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", help="Registered Compute PC name")
    args = parser.parse_args(argv)
    home = Path(os.getenv("JARVIS_HOME", "~/.local/share/jarvis")).expanduser().resolve()
    try:
        run(nodes.Registry(SimpleNamespace(home=home)), args.name)
    except ValueError as error:
        parser.exit(1, str(error) + "\n")
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, RecursionError, SyntaxError):
        parser.exit(1, "Telemetry update unconfirmed. Check SSH, source and permissions.\n")
    print(f"Telemetry verified for {args.name}. No keys or permissions changed.")


if __name__ == "__main__":
    main()
