"""Worker-side opt-in, run by compute_role_setup with trusted installer helpers."""

import base64
import grp
import hashlib
import json
import os
import pwd
import re
import stat
import sys
import tempfile
import time
from pathlib import Path

ORIGINAL = "d4108f615712859fc323b911de4440dd64d9e7aa1710530c62837b6fba38ed45"
MAX_INPUT = 200_000
COMMAND = "ExecStart=/usr/bin/python3 -I %h/.local/share/jarvis-agent/worker.py serve"


def config_directory(helpers, path):
    info = path.lstat()
    if stat.S_IMODE(info.st_mode) != 0o775:
        helpers.directory(path)
        return
    owner = pwd.getpwuid(os.getuid())
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != owner.pw_uid
        or info.st_gid != owner.pw_gid
        or info.st_gid != os.getgid()
        or any(u.pw_gid == info.st_gid and u.pw_uid != owner.pw_uid for u in pwd.getpwall())
        or any(name != owner.pw_name for name in grp.getgrgid(info.st_gid).gr_mem)
    ):
        raise ValueError("Untrusted configuration directory")


def matched(helpers, path, expected):
    actual = json.loads(helpers.read(path, 4096), object_pairs_hook=helpers.unique)
    if actual != expected or any(type(actual[k]) is not type(v) for k, v in expected.items()):
        raise ValueError("Permission mismatch")


def profile_file(helpers, agent, expected, *, tighten=False):
    # An older installation could have a group-writable profile inside
    # the owner's private directory. Only tighten the validated file itself.
    path = agent / "profile"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        mode = stat.S_IMODE(info.st_mode)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or mode not in (0o600, 0o664)
            or info.st_size > 128
        ):
            raise ValueError("Unsafe AI profile")
        raw = stream.read(129)
        if raw not in (expected, expected + b"\n"):
            raise ValueError("AI profile changed")
        if mode != 0o600 and tighten:
            backup = agent / "profile.before-role.json"
            data = dict(mode="0664", content=raw.decode("ascii"))
            if not os.path.lexists(backup):
                with tempfile.TemporaryDirectory(dir=agent) as tmp:
                    staged = Path(tmp) / backup.name
                    helpers.stage(staged, json.dumps(data).encode())
                    helpers.publish(staged, backup)
            matched(helpers, backup, data)
            if (
                not os.path.samestat(info, path.lstat())
                or os.fstat(fd).st_ctime_ns != info.st_ctime_ns
            ):
                raise ValueError("AI profile changed")
            os.fchmod(fd, 0o600)
            os.fsync(fd)
            if helpers.read(path, 128) != raw:
                raise ValueError("AI profile changed")


def install(helpers, root, agent, files, marker, grant, confirm):
    worker = root / "worker.py"
    backup = root / "worker.py.before-role"
    helper = root / "role_switch.py"
    if type(files) is not dict or set(files) != {worker.name, helper.name}:
        raise ValueError("Unexpected update manifest")
    before = helpers.read(worker)
    profile = f"{grant['profile']} {grant['agent_expires']}".encode()
    profile_file(helpers, agent, profile)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        staging = Path(tmp)
        for name, data in files.items():
            raw = base64.b64decode(data, validate=True)
            if not 0 < len(raw) <= helpers.MAX_SOURCE:
                raise ValueError("Source size")
            compile(raw, name, "exec")
            helpers.stage(staging / name, raw)
        changed = helpers.read(staging / worker.name) != before
        saved = os.path.lexists(backup)
        missing = not os.path.lexists(helper)
        active = os.path.lexists(marker)
        if changed and hashlib.sha256(before).hexdigest() != ORIGINAL:
            raise ValueError("Unexpected Compute worker")
        if saved and hashlib.sha256(helpers.read(backup)).hexdigest() != ORIGINAL:
            raise ValueError("Unexpected backup")
        if not missing and helpers.read(helper) != helpers.read(staging / helper.name):
            raise ValueError("Existing switch helper changed")
        if active:
            matched(helpers, marker, grant)
            if changed or missing:
                raise ValueError("Active installation changed")
        confirm()
        if helpers.read(worker) != before:
            raise ValueError("Compute worker changed")
        if changed and not saved:
            helpers.stage(staging / backup.name, before)
            helpers.publish(staging / backup.name, backup)
        profile_file(helpers, agent, profile, tighten=True)
        if missing:
            helpers.publish(staging / helper.name, helper)
        if changed:
            if helpers.read(worker) != before or helpers.read(backup) != before:
                raise ValueError("Compute worker changed")
            os.replace(staging / worker.name, worker)
        confirm()
        profile_file(helpers, agent, profile)
        if any(
            base64.b64encode(helpers.read(root / name)).decode() != encoded
            for name, encoded in files.items()
        ):
            raise ValueError("Installed sources changed")
        if not active:
            helpers.stage(staging / marker.name, json.dumps(grant).encode())
            helpers.publish(staging / marker.name, marker)
        matched(helpers, marker, grant)


def apply(home, body, helpers, roles):
    if (
        os.geteuid() == 0
        or type(body) is not dict
        or body.get("action") not in ("enable", "disable")
        or not home.is_absolute()
        or home.resolve(strict=True) != home
    ):
        raise ValueError("Invalid operator or action")
    enable = body["action"] == "enable"
    fields = {"action", "permit", "token", "profile", "expires", "agent_expires"}
    if set(body) != (fields | {"files"} if enable else fields):
        raise ValueError("Unexpected fields")
    for parent in (home, home / ".local", home / ".local/share"):
        helpers.directory(parent)
    for parent in (home / ".config", home / ".config/systemd"):
        config_directory(helpers, parent)
    root = home / ".local/share/jarvis-compute"
    agent = root.parent / "jarvis-agent"
    run = root / "run"
    unit = home / ".config/systemd/user/jarvis-agent.service"
    for parent in (root, run, agent, agent / "run", unit.parent):
        helpers.directory(parent, True)
    base = body["permit"]
    helpers.verify(root, base, removing=not enable)
    if (
        type(body["token"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", body["token"])
        or body["token"] == base["token"]
        or body["profile"] not in ("nine", "cpu", "coder", "dell", "qwen4-35-iq3")
        or type(body["agent_expires"]) is not int
        or not 0 < body["agent_expires"] < 4102444800
        or type(body["expires"]) is not int
        or body["expires"] != min(base["expires"], body["agent_expires"])
    ):
        raise ValueError("Invalid role permission")
    raw = helpers.read(unit)
    if [s.strip() for s in raw.decode().splitlines() if s.strip().startswith("Exec")] != [COMMAND]:
        raise ValueError("Unexpected service")
    ai_worker = helpers.read(agent / "worker.py")
    grant = {k: body[k] for k in ("token", "profile", "expires", "agent_expires")}
    grant["binding"] = hashlib.sha256(json.dumps(base, sort_keys=True).encode()).hexdigest()
    grant["unit_sha256"] = hashlib.sha256(raw).hexdigest()
    dedicated = dict(identity=grant["binding"], expires=base["expires"], max_threads=12)
    marker = root / "role-permit.json"

    def confirm():
        helpers.verify(root, base, removing=not enable)
        helpers.idle(run)
        matched(helpers, root / "dedicated.json", dedicated)
        try:
            status = roles._state(helpers, agent, unit)
        except roles.Refused as exc:
            raise ValueError("Verify the agent service is stopped and disabled") from exc
        if (
            os.path.lexists(run / "ai-role.json")
            or enable
            and grant["expires"] <= time.time()
            or status != "compute"
            or helpers.read(unit) != raw
            or helpers.read(agent / "worker.py") != ai_worker
        ):
            raise ValueError("Worker is not idle or its configuration changed")

    with (
        helpers.checked(run / "trial.guard", 0, lock=True),
        helpers.checked(run / "trial.resource", 0, lock=True),
        helpers.checked(agent / "run/agent.lock", 0, lock=True),
    ):
        confirm()
        if enable:
            install(helpers, root, agent, body["files"], marker, grant, confirm)
        elif os.path.lexists(marker):
            matched(helpers, marker, grant)
            marker.unlink()


def main(helpers, roles):
    os.umask(0o077)
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError
        apply(Path.home(), json.loads(raw, object_pairs_hook=helpers.unique), helpers, roles)
        print("ok")
    except Exception:
        sys.exit("Role setup refused. Check enrollment, service, files and jobs.")
