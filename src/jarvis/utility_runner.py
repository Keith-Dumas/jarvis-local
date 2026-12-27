"""Bounded transport for a single document check. No remote command or path."""

import hashlib
import json
import os
import selectors
import subprocess
import sys
import time
from pathlib import Path

from . import compute_nodes, document_audit

TIMEOUT = 35
RESPONSE_LIMIT = 4096


def _local_command(kind):
    return [sys.executable, "-I", "-B", "-S", str(Path(document_audit.__file__)), kind]


def route_digest(options):
    """Keep account and address details out of the preview ticket."""
    return hashlib.sha256("\0".join(options).encode("ascii")).digest()


def _remote_command(root, registration, expected_route=None):
    # Compare the exact arguments passed to SSH, even if the map changed after approval.
    options = compute_nodes.ssh_target(root.parent, registration["target"])
    if expected_route is not None and route_digest(options) != expected_route:
        raise ValueError("Document worker route changed. Preview the document again.")
    pins = []
    if "quick_pin" in registration:
        from .quick_pc import pin_options

        name = registration["id"]
        if compute_nodes.read_registration(root, name, (["document-audit"],))[0] != registration:
            raise ValueError("Document worker changed. Preview the document again.")
        pins = pin_options(
            root / "devices" / name / "known_hosts",
            registration["target"],
            expected=registration["quick_pin"],
        )
    return [
        *compute_nodes.SSH,
        *pins,
        "-oIdentitiesOnly=yes",
        "-oIdentityAgent=none",
        "-oControlMaster=no",
        "-oControlPath=none",
        "-i",
        str(root / "devices" / registration["id"] / "key"),
        *options,
    ]


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate report fields")
    return result


def _pipe(command, parts, check):
    """Keep stop and permission checks live even while SSH is blocked writing."""
    deadline = time.monotonic() + TIMEOUT
    response = bytearray()
    outgoing = [memoryview(block) for block in reversed(parts) if block]
    check()
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
        env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
    ) as process:
        try:
            with selectors.DefaultSelector() as poll:
                os.set_blocking(process.stdin.fileno(), False)
                if outgoing:
                    poll.register(process.stdin, selectors.EVENT_WRITE)
                else:
                    process.stdin.close()
                poll.register(process.stdout, selectors.EVENT_READ)
                while poll.get_map() or process.poll() is None:
                    check()
                    if time.monotonic() >= deadline:
                        raise TimeoutError
                    for key, _ in poll.select(0.1):
                        if key.fileobj is process.stdin:
                            check()
                            n = os.write(key.fd, outgoing[-1][:65536])
                            outgoing[-1] = outgoing[-1][n:]
                            if not outgoing[-1]:
                                outgoing.pop()
                            if not outgoing:
                                poll.unregister(process.stdin)
                                process.stdin.close()
                        else:
                            chunk = os.read(key.fd, RESPONSE_LIMIT + 1)
                            if not chunk:
                                poll.unregister(process.stdout)
                            response.extend(chunk)
                            if len(response) > RESPONSE_LIMIT or outgoing:
                                raise ValueError("Unexpected worker output")
            check()
            if process.returncode or outgoing:
                raise ValueError("Document check failed")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    return json.loads(response.decode("utf-8"), object_pairs_hook=_unique)


def run(root, data, kind, digest, recipient, check, *, expected_route=None):
    if recipient is None:
        cmd = _local_command(kind)
        parts = (data,)
    else:
        item, _, token = recipient
        cmd = _remote_command(root, item, expected_route)
        header = dict(version=1, token=token, kind=kind, size=len(data), sha256=digest)
        parts = (json.dumps(header, separators=(",", ":")).encode("ascii") + b"\n", data)
    reply = _pipe(cmd, parts, check)
    return document_audit.validate_report(reply, kind, len(data), digest)
