#!/usr/bin/env python3
"""Offline installer shipped with a JARVIS Linux helper kit. Run as a regular user."""

import argparse
import base64
import fcntl
import hashlib
import ipaddress
import json
import os
import pwd
import re
import runpy
import secrets
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

LAN = tuple(ipaddress.ip_network(s) for s in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
HOST_KEY = Path("/etc/ssh/ssh_host_ed25519_key.pub")


def fingerprint(key):
    if not isinstance(key, str) or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", key):
        raise ValueError("Expected an ED25519 public key.")
    raw = base64.b64decode(key.split()[1], validate=True)
    if not raw.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20") or len(raw) != 51:
        raise ValueError("Invalid ED25519 key.")
    return "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")


def _addresses():
    # Read local interfaces only. No address is probed.
    data = subprocess.run(
        ["/usr/sbin/ip", "-j", "-4", "address", "show", "up", "scope", "global"],
        timeout=4,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    hosts = []
    for interface in json.loads(data.stdout):
        for info in interface.get("addr_info", []):
            if info.get("family") == "inet" and info.get("scope") == "global":
                host = ipaddress.IPv4Address(info["local"])
                if any(host in net for net in LAN) and str(host) not in hosts:
                    hosts.append(str(host))
    return hosts


def local_identity(address=None):
    if sys.platform != "linux" or os.getuid() == 0 or os.getuid() != os.geteuid():
        raise ValueError("Run the helper on Linux as your normal account, without sudo.")
    user = pwd.getpwuid(os.getuid()).pw_name
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user) or user == "root":
        raise ValueError("Use a regular Linux account with a simple lowercase username.")
    try:
        st = HOST_KEY.lstat()
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != 0
            or st.st_mode & 0o022
            or st.st_size > 4096
        ):
            raise ValueError("Check OpenSSH host key permissions.")
        key = " ".join(HOST_KEY.read_text().split()[:2])
        fingerprint(key)
    except OSError:
        raise ValueError("A working OpenSSH server with an ED25519 host key is required.") from None
    hosts = _addresses()
    if not hosts:
        raise ValueError("Connect this PC to your private home network and retry.")
    if address is None:
        if len(hosts) == 1:
            address = hosts[0]
        else:
            print("Choose the address on the same private network as your laptop.")
            for n, host in enumerate(hosts, 1):
                print(f"  {n}. {host}")
            choice = input("Number > ").strip()
            if choice not in [str(i) for i in range(1, len(hosts) + 1)]:
                raise ValueError("No local address selected.")
            address = hosts[int(choice) - 1]
    if address not in hosts:
        raise ValueError("Choose a private IPv4 address configured on this PC.")
    return f"{user}@{address}", key


def check_login(home):
    """Create an absent authorization file only after the user has agreed."""
    home = Path(home)
    if not home.is_absolute() or home.resolve() != home:
        raise ValueError("Check your home directory.")
    ssh = home / ".ssh"
    auth = ssh / "authorized_keys"
    for folder in (home, ssh):
        if folder == ssh:
            folder.mkdir(mode=0o700, exist_ok=True)
        st = folder.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o7022:
            raise ValueError("Use an owner-managed home and .ssh directory without shared writes.")
    if not os.path.lexists(auth):
        auth.touch(mode=0o600, exist_ok=False)
    st = auth.lstat()
    if (
        not stat.S_ISREG(st.st_mode)
        or st.st_uid != os.getuid()
        or st.st_mode & 0o7022
        or st.st_nlink != 1
        or st.st_size > 1048576
    ):
        raise ValueError("Check .ssh/authorized_keys ownership, size and permissions.")
    return auth


def check_role(home, kind):
    """Refuse another role on this login, including orphaned worker authorizations."""
    roles = {"ai": "jarvis-agent", "docs": "jarvis-utilities", "compute": "jarvis-compute"}
    if kind not in roles:
        raise ValueError("Choose a valid helper kit.")
    data = home / ".local/share"
    for parent in (home / ".local", data, home / ".ssh"):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o7022:
            raise ValueError("Check helper directory ownership and permissions.")
    for role, folder in roles.items():
        if role != kind and os.path.lexists(data / folder):
            raise ValueError("Use a separate Linux account for each JARVIS role.")
    if os.path.lexists(home / ".ssh/authorized_keys"):
        current = check_login(home).read_bytes()
        # Never reactivate an older JARVIS key by installing a new worker at its path.
        if any(f".local/share/{folder}/worker.py".encode() in current for folder in roles.values()):
            raise ValueError("Existing worker authorization. Use a separate Linux account.")


@contextmanager
def locked_role(home, kind):
    """Serialize installations across all three kits without creating a lock file."""
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another JARVIS helper is being installed on this account.") from None
        info = os.fstat(fd)
        if (
            home.resolve() != home
            or info.st_uid != os.getuid()
            or info.st_mode & 0o7022
            or not os.path.samestat(info, home.lstat())
        ):
            raise ValueError("Check your home directory.")
        check_role(home, kind)
        yield
    finally:
        os.close(fd)


def _file(path, limit=65536):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or not 1 <= st.st_size <= limit:
        raise ValueError("Extract the complete, unmodified JARVIS kit into a private folder.")
    return path.read_bytes()


def load(folder, removing=False, *, kind="compute"):
    doc = json.loads(_file(folder / "invite.json", 4096))
    fields = {"v", "kind", "name", "label", "client_key", "nonce", "expires", "accept_until"}
    if kind == "docs":
        fields.add("hub_ip")
    if (
        type(doc) is not dict
        or doc.keys() != fields
        or type(doc["v"]) is not int
        or doc["v"] != 1
        or doc["kind"] != kind
        or type(doc["name"]) is not str
        or not re.fullmatch(r"[a-z][a-z0-9_-]{0,25}", doc["name"])
        or type(doc["label"]) is not str
        or not doc["label"].isprintable()
        or not 1 <= len(doc["label"]) <= 64
        or type(doc["nonce"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", doc["nonce"])
        or type(doc["expires"]) is not int
        or type(doc["accept_until"]) is not int
        or doc["accept_until"] > doc["expires"] - 120
    ):
        raise ValueError("This is not a valid JARVIS helper invitation.")
    fingerprint(doc["client_key"])
    if (
        not removing
        and not time.time() < doc["accept_until"] < doc["expires"] <= time.time() + 30 * 86400 + 120
    ):
        raise ValueError("Check both clocks or get a new kit. This pairing window is closed.")
    return doc


def _enroll(folder):
    _file(folder / "enroll.py")
    return runpy.run_path(str(folder / "enroll.py"))


def install(folder, home, doc, target, key):
    """Use only the existing restricted compression worker. Never install arbitrary extras."""
    files = {
        name: base64.b64encode(_file(folder / name)).decode()
        for name in ("worker.py", "compute_metrics.py")
    }
    grant = dict(token=secrets.token_hex(32), expires=doc["expires"], profiles=["compression"])
    with locked_role(home, "compute"):
        check_login(home)
        with receipt(folder, doc, target, key, grant["token"]) as path:
            config = dict(action="add", key=doc["client_key"], permit=grant, files=files)
            _enroll(folder)["apply"](home, config)
    return path


@contextmanager
def receipt(folder, doc, target, key, token):
    data = dict(
        v=1,
        kind=doc["kind"],
        name=doc["name"],
        nonce=doc["nonce"],
        target=target,
        host_key=key,
        token=token,
    )
    path = folder / "jarvis-pair.json"
    if os.path.lexists(path):
        raise ValueError("A pairing file already exists. Keep it or extract a fresh kit.")
    with os.fdopen(os.open(path, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600), "wb") as f:
        created = os.fstat(f.fileno())
        try:
            if created.st_mode & 0o077:
                raise ValueError("Extract the kit to a private local folder on this Linux PC.")
            f.write(json.dumps(data).encode() + b"\n")
            f.flush()
            os.fsync(f.fileno())
            yield path
        except BaseException:
            if os.path.samestat(created, path.lstat()):
                path.unlink()
            raise


def remove(folder, home, doc):
    root = home / ".local/share/jarvis-compute"
    # The existing multi-profile revoker can also clean up pool tools. A quick
    # compression-only kit must never remove files that were added afterwards.
    enroll = _enroll(folder)
    checked = enroll["checked"]
    for directory in (home / ".local", root.parent, root, root / "run"):
        checked(directory, True)
    if set(os.listdir(root)) != {"worker.py", "compute_metrics.py", "permit.json", "run"}:
        raise ValueError("Compute folder changed. Check the installation before removal.")
    for path in (root / "run").iterdir():
        if path.name not in ("trial.guard", "trial.resource", "trial.json"):
            raise ValueError("Stop all tests and check the Compute working directory.")
        checked(path)
    grant = json.loads(_file(root / "permit.json", 4096))
    if grant.get("profiles") != ["compression"] or grant.get("expires") != doc["expires"]:
        raise ValueError("This invitation does not match the installed helper.")
    enroll["apply"](home, dict(action="remove", permit=grant, key=doc["client_key"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address", help="this PC’s private LAN IPv4 address")
    parser.add_argument("--remove", action="store_true", help="revoke this kit’s restricted key")
    args = parser.parse_args()
    os.umask(0o077)
    folder = Path(__file__).resolve().parent
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    if os.getuid() == 0 or os.geteuid() != os.getuid() or home != Path.home():
        raise ValueError("Run this kit as your regular Linux user with its own home directory.")
    doc = load(folder, args.remove)
    print(f"JARVIS Compute • {doc['label']}")
    print("Laptop key", fingerprint(doc["client_key"]))
    if args.remove:
        if input("Type REMOVE to revoke this helper and archive its worker > ").strip() == "REMOVE":
            remove(folder, home, doc)
            print("Helper revoked. Pause or forget this PC in JARVIS.")
        return
    if sys.version_info < (3, 11) or not os.access("/usr/bin/systemd-run", os.X_OK):
        raise ValueError("This helper needs Python 3.11 or newer and systemd-run.")
    target, key = local_identity(args.address)
    print("Helper account", target)
    print("Helper host key", fingerprint(key))
    print("Grant ends", datetime.fromtimestamp(doc["expires"], timezone.utc).isoformat())
    print("Compare the laptop key above with JARVIS before continuing.")
    print("This adds a restricted SSH key for hardware readings and short synthetic compression")
    print("tests. It backs up your authorized keys and does not change the SSH server.")
    if input("Type ALLOW to install > ").strip() != "ALLOW":
        return
    receipt = install(folder, home, doc, target, key)
    print("Return only this private file to the laptop and open it in Add PC.")
    print(receipt)
    print("Confirm this helper host key on the laptop", fingerprint(key))
    print("Delete the pairing file after verification. Keep the kit for removal.")


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError,
        OSError,
        TypeError,
        KeyError,
        RecursionError,
        EOFError,
        subprocess.SubprocessError,
    ) as exc:
        if isinstance(exc, ValueError) and type(exc) is ValueError:
            sys.exit(str(exc))
        sys.exit("Setup failed. Check the kit, SSH service and private file permissions.")
