"""Restricted, opt-in handoff of a single dedicated PC to its installed AI unit."""

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import signal
import stat
import subprocess
import tempfile
import time

UNIT = "jarvis-agent.service"
MARKER = "ai-role.json"
LAST = "role-last.json"
HEX = re.compile("[a-f0-9]{64}")
PROPERTIES = (
    "Id",
    "FragmentPath",
    "UnitFileState",
    "LoadState",
    "NeedDaemonReload",
    "DropInPaths",
    "ExecStart",
    "ActiveState",
    "MainPID",
)


class Refused(Exception):
    pass


def _read(w, path, limit=4096):
    w.private(path, limit=limit)
    return path.read_bytes()


def _doc(w, path):
    return json.loads(_read(w, path), object_pairs_hook=w.unique)


def _save(w, name, obj):
    # Persist the reservation before starting the service, even across a crash.
    with tempfile.TemporaryDirectory(dir=w.RUN) as tmp:
        path = os.path.join(tmp, name)
        with open(path, "x") as out:
            os.fchmod(out.fileno(), 0o600)
            json.dump(obj, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(path, w.RUN / name)
    _sync(w)


def _sync(w):
    fd = os.open(w.RUN, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def _lock(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        s = os.fstat(fd)
        if (
            not stat.S_ISREG(s.st_mode)
            or s.st_uid != os.getuid()
            or s.st_nlink != 1
            or stat.S_IMODE(s.st_mode) != 0o600
        ):
            raise ValueError
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("busy") from None
        yield
    finally:
        os.close(fd)


def _grant(w, body, agent, unit):
    base = w._base_permit()
    grant = _doc(w, w.ROOT / "role-permit.json")
    dedicated = _doc(w, w.ROOT / "dedicated.json")
    binding = w.identity(base)
    if (
        type(grant) is not dict
        or set(grant) != {"token", "binding", "expires", "agent_expires", "profile", "unit_sha256"}
        or grant["binding"] != binding
        or "randomx" not in base["profiles"]
        or dedicated != dict(identity=binding, expires=base["expires"], max_threads=12)
        or type(dedicated["expires"]) is not int
        or type(dedicated["max_threads"]) is not int
        or grant["profile"] not in ("nine", "cpu", "dell", "coder", "qwen4-35-iq3")
        or type(grant["agent_expires"]) is not int
        or type(grant["expires"]) is not int
        or grant["expires"] != min(grant["agent_expires"], base["expires"])
        or not HEX.fullmatch(grant["token"])
        or hmac.compare_digest(grant["token"], base["token"])
        or not hmac.compare_digest(grant["token"], body["token"])
    ):
        raise ValueError
    if grant["expires"] <= time.time():
        raise Refused("expired")
    w.private(agent, True)
    w.private(agent / "run", True)
    w.private(agent / "worker.py", limit=65536)
    profile = _read(w, agent / "profile").decode("ascii").split()
    if profile != [grant["profile"], str(grant["agent_expires"])]:
        raise ValueError
    if unit.resolve(strict=True) != unit or agent.resolve(strict=True) != agent:
        raise ValueError
    parent = unit.parent.lstat()
    if parent.st_uid != os.getuid() or parent.st_mode & 0o7022:
        raise ValueError
    raw = _read(w, unit, 65536)
    commands = [
        line.strip() for line in raw.decode().splitlines() if line.strip().startswith("Exec")
    ]
    if hashlib.sha256(raw).hexdigest() != grant["unit_sha256"] or commands != [
        "ExecStart=/usr/bin/python3 -I %h/.local/share/jarvis-agent/worker.py serve"
    ]:
        raise ValueError
    return grant


def _idle(w):
    try:
        trial = _doc(w, w.RUN / "trial.json")
    except FileNotFoundError:
        return
    if trial["state"] in w.ACTIVE:
        age = w.now() - trial["start"]
        if 0 <= age < w.MAX_SECONDS[trial["profile"]] + 5:
            raise Refused("busy")


def _consume(w, body):
    if abs(time.time_ns() // 1_000_000 - body["issued"]) > 15_000:
        raise Refused("stale")
    try:
        last = _doc(w, w.RUN / LAST)
    except FileNotFoundError:
        pass
    else:
        if (
            type(last) is not dict
            or set(last) != {"issued", "nonce"}
            or type(last["issued"]) is not int
            or not w.ID.fullmatch(last["nonce"])
        ):
            raise ValueError
        if body["issued"] <= last["issued"] or body["nonce"] == last["nonce"]:
            raise Refused("stale")
    _save(w, LAST, {"issued": body["issued"], "nonce": body["nonce"]})


def _systemctl(action):
    args = ["/usr/bin/systemctl", "--user", action]
    if action == "show":
        args += ["--all", "--property=" + ",".join(PROPERTIES)]
    try:
        return subprocess.run(
            [*args, UNIT],
            check=True,
            timeout=3 if action == "show" else 17,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={
                "LANG": "C",
                "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}",
                "PATH": "/usr/bin:/bin",
            },
        ).stdout.decode()
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise Refused("service") from None


def _state(w, agent, unit):
    props = w.unique([line.split("=", 1) for line in _systemctl("show").splitlines()])
    command = f"/usr/bin/python3 -I {agent}/worker.py serve"
    if (
        props["Id"] != UNIT
        or props["FragmentPath"] != str(unit)
        or props["UnitFileState"] != "disabled"
        or props["LoadState"] != "loaded"
        or props["NeedDaemonReload"] != "no"
        or props["DropInPaths"]
        or not props["ExecStart"].startswith("{ path=/usr/bin/python3 ; argv[]=" + command + " ;")
        or props["ExecStart"].count("argv[]=") != 1
    ):
        raise ValueError
    state = props["ActiveState"]
    if state == "active" and int(props["MainPID"]) > 0:
        return "ai"
    if state == "inactive" and props["MainPID"] == "0":
        return "compute"
    if state == "failed" and props["MainPID"] == "0":
        return "failed"
    raise Refused("busy")


def _change(w, body, grant, agent, unit):
    _idle(w)
    marker = {k: grant[k] for k in ("binding", "agent_expires", "unit_sha256")}
    try:
        prior = _doc(w, w.RUN / MARKER)
        if prior != marker or type(prior["agent_expires"]) is not int:
            raise ValueError
        reserved = True
    except FileNotFoundError:
        reserved = False
    _consume(w, body)
    role = body["role"]
    state = _state(w, agent, unit)
    if state == "ai" and not reserved:
        raise Refused("busy")
    if state != "ai" and w.model_active():
        raise Refused("busy")
    if _grant(w, body, agent, unit) != grant:
        raise ValueError
    if role == "ai" and not reserved:
        _save(w, MARKER, marker)
    if state != role:
        _systemctl("start" if role == "ai" else "stop")
        if _state(w, agent, unit) != role:
            raise Refused("service")
    if _grant(w, body, agent, unit) != grant:
        raise ValueError
    if role == "compute":
        if w.model_active():
            raise Refused("busy")
        if reserved:
            (w.RUN / MARKER).unlink()
            _sync(w)
    return {"role": role, "nonce": body["nonce"]}


def switch(w, body):
    try:
        if (
            type(body) is not dict
            or set(body) != {"type", "role", "token", "issued", "nonce"}
            or body["type"] != "role_switch"
            or body["role"] not in ("ai", "compute")
            or not HEX.fullmatch(body["token"])
            or not w.ID.fullmatch(body["nonce"])
            or type(body["issued"]) is not int
        ):
            raise ValueError
        agent = w.ROOT.parent / "jarvis-agent"
        unit = w.ROOT.parents[2] / ".config/systemd/user" / UNIT
        grant = _grant(w, body, agent, unit)
        signal.alarm(30)
        with (
            _lock(w.RUN / "trial.guard"),
            _lock(w.RUN / "trial.resource"),
            _lock(agent / "run/agent.lock"),
        ):
            if grant != _grant(w, body, agent, unit):
                raise ValueError
            return _change(w, body, grant, agent, unit)
    except Refused as exc:
        return {"role_error": str(exc)}
    except w.Expired:
        return {"role_error": "expired"}
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return {"role_error": "permission"}
