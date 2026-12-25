"""Stage a private, expiring document checker. No network, installation or key edits."""

import argparse
import base64
import hashlib
import ipaddress
import json
import os
import re
import secrets
import stat
import time
from datetime import UTC, datetime
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
NETWORKS = tuple(
    ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
COMMAND = r"/usr/bin/python3 -I -B -S \"$HOME/.local/share/jarvis-utilities/worker.py\""


def private_address(address):
    if not isinstance(address, str) or not any(
        ipaddress.IPv4Address(address) in network for network in NETWORKS
    ):
        raise ValueError("Use a private IPv4 address")


def public_key(line):
    fields = line.split()
    if (
        len(line.splitlines()) != 1
        or len(fields) < 2
        or fields[0] != "ssh-ed25519"
        or len(line) > 8192
    ):
        raise ValueError("Use one dedicated Ed25519 public key without options")
    blob = base64.b64decode(fields[1], validate=True)
    if len(blob) != 51 or not blob.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20"):
        raise ValueError("Invalid Ed25519 public key")
    return base64.b64encode(blob).decode()


def encoded(value):
    return (json.dumps(value, indent=2) + "\n").encode()


def contents(name, target, hub_ip, expires, public, *, label=None):
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,25}", name) or name in {"local", "host"}:
        raise ValueError("Choose a unique lowercase utility ID")
    if label is None:
        label = name
    if not label.isprintable() or not label.strip() or len(label) > 64:
        raise ValueError("Choose a printable label of 1 to 64 characters")
    user, _, address = target.partition("@")
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user) or user == "root":
        raise ValueError("Use a non-administrator user@private-IPv4 target")
    private_address(address)
    private_address(hub_ip)
    if hub_ip == address:
        raise ValueError("Choose distinct laptop and worker addresses")
    if type(expires) is not int or not time.time() < expires < 4102444800:
        raise ValueError("Choose a future UTC expiry before 2100")
    key = public_key(public)
    deadline = datetime.fromtimestamp(expires, UTC).strftime("%Y%m%d%H%M%SZ")
    authorization = (
        f'restrict,from="{hub_ip}",expiry-time="{deadline}",command="{COMMAND}" '
        f"ssh-ed25519 {key} jarvis-utility-{name}\n"
    )
    token = secrets.token_hex(32)
    device = dict(
        id=name,
        label=label,
        target=target,
        expires=expires,
        token=token,
        profiles=["document-audit"],
    )
    permit = dict(version=1, hub_ip=hub_ip, expires=expires, token=token)
    return {
        "device.json": encoded(device),
        "worker/authorized_key": authorization.encode(),
        "worker/check_key.py": (SOURCE.parent / "agents/check_key.py").read_bytes(),
        "worker/worker.py": (SOURCE / "worker.py").read_bytes(),
        "worker/permit.json": encoded(permit),
        "worker/document_audit.py": (
            SOURCE.parents[1] / "src/jarvis/document_audit.py"
        ).read_bytes(),
    }


def stage(folder, files):
    # Require a new staging tree. Never reuse an existing kit or follow a link.
    folder.mkdir(mode=0o700)
    (folder / "worker").mkdir(mode=0o700)
    checks = []
    for name, data in files.items():
        path = folder / name
        with path.open("xb") as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(data)
        if path.parent == folder / "worker":
            checks.append(f"{hashlib.sha256(data).hexdigest()}  {path.name}\n")
    with (folder / "worker/SHA256SUMS").open("x") as out:
        os.fchmod(out.fileno(), 0o600)
        out.writelines(checks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id", required=True, help="Lowercase PC ID, for example dell")
    parser.add_argument("--label", help="Display name in JARVIS")
    parser.add_argument("--target", required=True, help="Worker user@private-IPv4")
    parser.add_argument("--hub-ip", required=True, help="Laptop private IPv4 as seen by worker")
    parser.add_argument("--until", required=True, help="UTC YYYY-MM-DDTHH:MM:SSZ")
    parser.add_argument("--public-key", type=Path, required=True, help="Dedicated Ed25519 .pub")
    parser.add_argument("--out", type=Path, required=True, help="New private staging directory")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        deadline = datetime.strptime(args.until, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        info = args.public_key.lstat()
        if (
            args.public_key.suffix != ".pub"
            or not stat.S_ISREG(info.st_mode)
            or info.st_size > 8192
        ):
            raise ValueError("Use a regular .pub file")
        files = contents(
            args.id,
            args.target,
            args.hub_ip,
            int(deadline.timestamp()),
            args.public_key.read_text(),
            label=args.label,
        )
        stage(args.out, files)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f"Staged a document checker for {args.id}. Only worker/ goes to the worker PC.")
    print("Keep the kit private. See deploy/utilities/README.md for setup and retirement.")


if __name__ == "__main__":
    main()
