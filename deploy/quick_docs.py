#!/usr/bin/env python3
"""Install one independently authorized document checker on this Linux PC."""

import argparse
import fcntl
import json
import os
import pwd
import runpy
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

FILES = {"worker.py", "document_audit.py", "permit.json"}


def _tools(folder):
    return (
        runpy.run_path(str(folder / "_identity.py")),
        runpy.run_path(str(folder / "enroll.py")),
        runpy.run_path(str(folder / "deploy/utilities/prepare.py")),
        runpy.run_path(str(folder / "deploy/agents/check_key.py"))["verify"],
    )


def _paths(home, common, keys):
    auth = common["check_login"](home)
    root = home / ".local/share/jarvis-utilities"
    for path in (home / ".local", root.parent):
        path.mkdir(mode=0o700, exist_ok=True)
        keys["checked"](path, True)
    return auth, root


def _put(path, data):
    with path.open("xb") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def install(folder, home, doc, target, key):
    tools = _tools(folder)
    with tools[0]["locked_role"](home, "docs"):
        return _install(folder, home, doc, target, key, tools)


def _install(folder, home, doc, target, key, tools):
    common, keys, worker, verify = tools
    files = worker["contents"](
        doc["name"], target, doc["hub_ip"], doc["expires"], doc["client_key"], label=doc["label"]
    )
    token = json.loads(files["device.json"])["token"]
    entry = files["worker/authorized_key"]
    auth, root = _paths(home, common, keys)
    backup = auth.with_name("authorized_keys.before-docs-" + doc["nonce"][:20])
    with auth.open("rb") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        mode = keys["checked"](auth)
        before = f.read()
        if os.path.lexists(root) or b" jarvis-utility-" in before:
            raise ValueError("An existing document worker must be removed before pairing.")
        prefix = before if not before or before.endswith(b"\n") else before + b"\n"
        verify(prefix, prefix + entry, entry)
        with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
            stage = Path(tmp) / "staged"
            stage.mkdir(mode=0o700)
            for name in FILES:
                _put(stage / name, files["worker/" + name])
            with common["receipt"](folder, doc, target, key, token) as receipt:
                _put(backup, before)
                stage.rename(root)
                try:
                    keys["replace_keys"](auth, before, prefix + entry, mode)
                except BaseException:
                    root.rename(stage)
                    raise
                return receipt


def remove(folder, home, doc):
    common, keys, worker, verify = _tools(folder)
    auth, root = _paths(home, common, keys)
    worker["private_address"](doc["hub_ip"])
    expiry = datetime.fromtimestamp(doc["expires"], timezone.utc).strftime("%Y%m%d%H%M%SZ")
    entry = (
        f'restrict,from="{doc["hub_ip"]}",expiry-time="{expiry}",command="{worker["COMMAND"]}" '
        f"{doc['client_key']} jarvis-utility-{doc['name']}\n"
    ).encode()
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        keys["checked"](root, True)
        if set(os.listdir(fd)) != FILES:
            raise ValueError("Worker directory changed. Check it before removing anything.")
        for name in FILES:
            keys["checked"](root / name)
        grant = json.loads(common["_file"](root / "permit.json", 1024))
        archive = root.with_name(".retired-docs-" + doc["nonce"][:20])
        if (
            grant["hub_ip"] != doc["hub_ip"]
            or grant["expires"] != doc["expires"]
            or os.path.lexists(archive)
            or not os.path.samestat(root.lstat(), os.fstat(fd))
        ):
            raise ValueError("This installation does not match the kit.")
        with auth.open("rb") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            mode = keys["checked"](auth)
            before = f.read()
            if before.splitlines(keepends=True).count(entry) != 1:
                raise ValueError("The matching authorization was not found.")
            after = before.replace(entry, b"", 1)
            verify(after, before, entry)
            keys["replace_keys"](auth, before, after, mode)
            root.rename(archive)
            (archive / "permit.json").unlink()
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address", help="this computer’s local IPv4 address")
    parser.add_argument("--remove", action="store_true", help="revoke this kit’s key")
    args = parser.parse_args()
    os.umask(0o077)
    folder = Path(__file__).resolve().parent
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    if os.getuid() == 0 or os.geteuid() != os.getuid() or home != Path.home():
        raise ValueError("Use your regular Linux account without sudo.")
    common = runpy.run_path(str(folder / "_identity.py"))
    doc = common["load"](folder, args.remove, kind="docs")
    print(f"JARVIS document checker • {doc['label']}")
    print("Laptop key", common["fingerprint"](doc["client_key"]))
    if args.remove:
        if input("Type REMOVE to revoke your document checker > ").strip() == "REMOVE":
            remove(folder, home, doc)
            print("Access revoked. Forget this checker in JARVIS.")
        return
    target, key = common["local_identity"](args.address)
    _tools(folder)[2]["private_address"](doc["hub_ip"])
    print("Helper account", target)
    print("Helper host key", common["fingerprint"](key))
    print("Only this laptop address is allowed", doc["hub_ip"])
    print("Grant ends", datetime.fromtimestamp(doc["expires"], timezone.utc).isoformat())
    print("Compare the laptop fingerprint with JARVIS first. This adds a restricted SSH key.")
    print("This PC will receive the full text of each explicitly approved document in memory.")
    if input("Type ALLOW to install > ").strip() == "ALLOW":
        receipt = install(folder, home, doc, target, key)
        print("Return this private file to the laptop and open it in Add PC.")
        print(receipt)
        print("Confirm the helper host key on the laptop", common["fingerprint"](key))
        print("After pairing, delete the receipt. Keep the kit for removal.")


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
        if type(exc) is ValueError:
            sys.exit(str(exc))
        sys.exit("Check your Linux account, OpenSSH, kit and private file permissions.")
