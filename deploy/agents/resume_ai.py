"""Resume this boot's AI worker only for a still-reserved, unexpired registration.

Installed by the machine owner under their normal Linux account. This has no
network interface, accepts no requests, and cannot change the Compute role.
"""

import hashlib
import json
import os
import runpy
import stat
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

UNIT = "jarvis-agent.service"
START = "ExecStart=/usr/bin/python3 -I %h/.local/share/jarvis-agent/worker.py serve"


def _private(path, is_dir=False):
    s = path.lstat()
    if (
        path.resolve(strict=True) != path
        or s.st_uid != os.getuid()
        or (s.st_mode & 0o022)
        or not (stat.S_ISDIR if is_dir else stat.S_ISREG)(s.st_mode)
        or (not is_dir and (s.st_nlink != 1 or s.st_size > 128_000))
    ):
        raise ValueError("Check worker files")
    return path


def pin(home):
    """Bind the opt-in to these files, service, AI lease and role marker."""
    agent = home / ".local/share/jarvis-agent"
    compute = agent.parent / "jarvis-compute"
    unit = home / ".config/systemd/user" / UNIT
    for directory in (agent, agent / "run", compute, compute / "run", unit.parent):
        _private(directory, True)
    paths = (
        agent / "profile",
        agent / "worker.py",
        compute / "worker.py",
        compute / "role_switch.py",
        compute / "run/ai-role.json",
        unit,
    )
    hashes = [hashlib.sha256(_private(path).read_bytes()).hexdigest() for path in paths]
    _, expiry = paths[0].read_text().split()
    marker = json.loads(paths[-2].read_bytes())
    if (
        type(marker) is not dict
        or set(marker) != {"binding", "agent_expires", "unit_sha256"}
        or type(marker["agent_expires"]) is not int
        or marker["agent_expires"] != int(expiry)
        or int(expiry) <= time.time()
        or marker["unit_sha256"] != hashes[-1]
        or [s.strip() for s in unit.read_text().splitlines() if s.strip().startswith("Exec")]
        != [START]
    ):
        raise ValueError("No current AI reservation")
    return hashlib.sha256("".join(hashes).encode("ascii")).hexdigest()


def resume(home, expected, worker, role):
    agent = home / ".local/share/jarvis-agent"
    unit = home / ".config/systemd/user" / UNIT
    if worker.RUN != agent.parent / "jarvis-compute/run" or role.UNIT != UNIT:
        raise ValueError
    with ExitStack() as stack:
        for path in (
            worker.RUN / "trial.guard",
            worker.RUN / "trial.resource",
            agent / "run/agent.lock",
        ):
            stack.enter_context(role._lock(path))
        if pin(home) != expected:
            return False
        role._idle(worker)
        if role._state(worker, agent, unit) != "compute" or worker.model_active():
            return False
        # Existing service only. Never enable the unit, change a role, override
        # a failure or renew a lease. A later Compute handoff stays authoritative.
        if pin(home) != expected:
            return False
        role._systemctl("start")
        return True


def main():
    home = Path.home()
    root = home / ".local/share/jarvis-compute"
    try:
        expected = _private(root / "resume-ai.pin").read_text().strip()
        if pin(home) != expected:
            return
        worker = SimpleNamespace(**runpy.run_path(str(root / "worker.py")))
        role = SimpleNamespace(**runpy.run_path(str(root / "role_switch.py")))
        try:
            resume(home, expected, worker, role)
        except role.Refused:
            return
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return


if __name__ == "__main__":
    main()
