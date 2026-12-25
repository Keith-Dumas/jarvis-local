#!/usr/bin/env python3
"""Opt in to switching one existing, paused AI registration and dedicated Compute PC."""

import argparse
import base64
import contextlib
import fcntl
import json
import os
import re
import secrets
import shlex
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT / "src"), str(PROJECT / "scripts")]
from compute_dedicated_setup import publish, source  # noqa: E402

from jarvis import agent_nodes, compute_dedicated  # noqa: E402
from jarvis import compute_nodes as nodes  # noqa: E402


def remote(home, target, body):
    # Only fixed, operator-owned installer sources go in the command. The
    # enrollment and one-purpose role secret travel over standard input.
    code = "\n".join(
        (
            "from types import ModuleType",
            "helpers = ModuleType('dedicated_install')",
            f"exec({source('dedicated_install.py')!r}, helpers.__dict__)",
            "roles = ModuleType('role_switch')",
            f"exec({source('role_switch.py')!r}, roles.__dict__)",
            source("role_install.py").decode(),
            "main(helpers, roles)",
        )
    )
    result = subprocess.run(
        [
            *nodes.SSH,
            *nodes.ssh_target(home, target),
            "/usr/bin/python3 -I -c " + shlex.quote(code),
        ],
        input=json.dumps(body).encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=45,
    )
    if result.returncode or result.stdout.strip() != b"ok":
        raise ValueError("Role setup unconfirmed. Check the idle worker and retry.")


def record(path, binding, base, agent):
    stamp = nodes.private(path)
    if stat.S_IMODE(path.lstat().st_mode) != 0o600:
        raise ValueError("Check private role permission files.")
    doc = json.loads(path.read_bytes())
    if (
        type(doc) is not dict
        or set(doc)
        != {"token", "binding", "agent", "profile", "agent_expires", "agent_key", "expires"}
        or doc["binding"] != binding
        or not agent_nodes.valid_name(doc["agent"])
        or agent is not None
        and doc["agent"] != agent
        or doc["profile"] not in agent_nodes.PROFILES
        or type(doc["agent_expires"]) is not int
        or not 0 < doc["agent_expires"] < 4102444800
        or type(doc["expires"]) is not int
        or doc["expires"] != min(base["expires"], doc["agent_expires"])
        or type(doc["agent_key"]) is not list
        or len(doc["agent_key"]) != 4
        or any(type(i) is not int for i in doc["agent_key"])
        or type(doc["token"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", doc["token"])
        or doc["token"] == base["token"]
        or nodes.private(path) != stamp
    ):
        raise ValueError("Unexpected role permission. Check the original enrollment.")
    return doc


def pairing(registry, item, stamp, agent):
    root = registry.root
    target = item["target"]
    ai = agent_nodes.Registry(SimpleNamespace(home=root.parent))
    peer, revision = ai._read(agent, with_stamp=True)
    host = target.split("@")[1]
    for slots, expected in ((registry, (item, stamp)), (ai, (peer, revision))):
        matching = [pair for pair in slots._snapshots() if pair[0]["target"].split("@")[1] == host]
        if matching != [expected]:
            raise ValueError("Use a unique Compute and AI registration on this host.")
    if (
        not registry._current(item, stamp)
        or not item["enabled"]
        or compute_dedicated.target(root, item["id"]) != target
        or peer["target"] != target
        or peer["enabled"]
        or not ai._current(peer, revision)
    ):
        raise ValueError("Use the same SSH target, a current dedicated PC and a paused AI agent.")
    return peer, revision


def change(registry, action, name, agent):
    root, folder = registry.root, registry.root / "roles"
    active, pending = folder / (name + ".json"), folder / ("." + name + ".pending")
    enable = action == "enable"
    if nodes.role_held(root, name):
        raise ValueError("Return to Compute and confirm the handover first.")
    item, stamp, base_token = nodes._load(root, name)
    binding = compute_dedicated.binding(item, stamp, base_token)
    base = dict(token=base_token, profiles=item["profiles"], expires=item["expires"])
    exists, retry = os.path.lexists(active), os.path.lexists(pending)
    if exists and retry:
        raise ValueError("Conflicting role permissions.")
    if exists or retry:
        grant = record(active if exists else pending, binding, base, agent)
    elif not enable:
        raise ValueError("No matching role permission.")
    if enable:
        peer, revision = pairing(registry, item, stamp, agent)
        expected = dict(
            binding=binding,
            agent=agent,
            profile=peer["profile"],
            agent_expires=peer["expires"],
            agent_key=list(revision[1]),
            expires=min(item["expires"], peer["expires"]),
        )
        if not exists and not retry:
            grant = dict(expected, token=secrets.token_hex(32))
            if grant["token"] == base_token:
                raise ValueError("A separate role permission is required.")
            publish(pending, grant)
        elif grant != dict(expected, token=grant["token"]):
            raise ValueError("AI registration changed. Revoke the earlier grant first.")
    elif exists:
        # Immediately withdraw switch access. Retain the exact permission
        # privately until the worker confirms its own copy is gone.
        active.rename(pending)
    staged = active if enable and exists else pending
    body = dict(action=action, permit=base)
    body.update({k: grant[k] for k in ("token", "profile", "expires", "agent_expires")})
    if enable:
        body["files"] = {
            n: base64.b64encode(source(n)).decode() for n in ("worker.py", "role_switch.py")
        }

    def current():
        if (
            nodes.role_held(root, name)
            or nodes._load(root, name) != (item, stamp, base_token)
            or record(staged, binding, base, agent) != grant
            or enable
            and pairing(registry, item, stamp, agent) != (peer, revision)
        ):
            raise ValueError("Registration or role changed. Recheck before retrying.")

    current()
    remote(root.parent, item["target"], body)
    current()
    if not enable:
        pending.unlink()
    elif not exists:
        if os.path.lexists(active):
            raise ValueError("Unexpected role permission.")
        pending.rename(active)


def run(registry, action, name, agent=None):
    if (
        os.geteuid() == 0
        or action not in ("enable", "disable")
        or not nodes.valid_name(name)
        or (action == "enable" or agent is not None)
        and not agent_nodes.valid_name(agent)
    ):
        raise ValueError("Use an unprivileged account and registered device and agent names.")
    root = registry.root
    nodes.private(root, True)
    with contextlib.ExitStack() as stack:
        for kind in ("dedicated", "roles"):
            folder = root / kind
            if kind == "roles" and action == "enable":
                folder.mkdir(mode=0o700, exist_ok=True)
            nodes.private(folder, True)
            if stat.S_IMODE(folder.lstat().st_mode) != 0o700:
                raise ValueError("Check private Compute directories.")
            fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        change(registry, action, name, agent)


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("enable", "disable"))
    parser.add_argument("name", help="Dedicated Compute device")
    parser.add_argument("agent", nargs="?", help="Paused AI agent, required for enable")
    args = parser.parse_args(argv)
    home = Path(os.getenv("JARVIS_HOME", "~/.local/share/jarvis")).expanduser().resolve()
    try:
        run(nodes.Registry(SimpleNamespace(home=home)), args.action, args.name, args.agent)
    except ValueError as exc:
        parser.exit(1, str(exc) + "\n")
    except (OSError, KeyError, TypeError, RecursionError, SyntaxError, subprocess.SubprocessError):
        parser.exit(1, "Role setup unconfirmed. Check registrations, SSH and idle status. Retry.\n")
    print(f"Role switching {args.action}d for {args.name}. No jobs or services started.")


if __name__ == "__main__":
    main()
