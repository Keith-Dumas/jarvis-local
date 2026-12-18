"""Finish pending tier measurements after long downloads, without opening user data.

Use --watch in a detached process to wait for installers. A running JARVIS turn
or another loaded model defers verification. Failures remain visible in durable
status and logs; --retry-failed explicitly re-runs failed model checks.
"""

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from benchmark_model_tiers import request

from jarvis.config import Settings
from jarvis.database import utc_now
from jarvis.model_tiers import TIERS


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--retry-failed", action="store_true")
    args = parser.parse_args()
    settings = Settings.from_env()
    root = Path(__file__).resolve().parents[1]
    state_dir = settings.home / "model-setup"
    state_dir.mkdir(mode=0o700, exist_ok=True)
    destination = state_dir / "verification.json"
    state = {"started_at": utc_now(), "tiers": {}}
    if destination.exists():
        state = json.loads(destination.read_text())
        if args.retry_failed:
            state["tiers"] = {
                name: row for name, row in state["tiers"].items() if row.get("phase") != "failed"
            }

    def save():
        state["updated_at"] = utc_now()
        temporary = destination.with_suffix(".tmp")
        with temporary.open("w") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(state, stream, indent=2)
        temporary.replace(destination)

    with (state_dir / "verification.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            try:
                installed = {
                    row["name"]: row for row in request(settings.ollama_url, "tags")["models"]
                }
                state.pop("connection_error", None)
            except (OSError, ValueError) as exc:
                state["connection_error"] = str(exc)
                save()
                if not args.watch:
                    raise
                time.sleep(30)
                continue
            for tier, profile in TIERS.items():
                old = state["tiers"].get(tier, {})
                model = installed.get(profile["model"])
                if (
                    old.get("phase") in {"verified", "failed"}
                    and model
                    and old.get("digest") == model["digest"]
                ):
                    continue
                if not model:
                    state["tiers"][tier] = {
                        "phase": "waiting_for_download",
                        "model": profile["model"],
                    }
                    continue
                log_path = root / "dist" / ("tier-" + tier + "-benchmark.log")
                log_path.parent.mkdir(exist_ok=True)
                state["tiers"][tier] = {
                    "phase": "testing",
                    "model": profile["model"],
                    "digest": model["digest"],
                    "log": str(log_path),
                }
                save()
                with log_path.open("a") as log:
                    try:
                        process = subprocess.run(
                            [sys.executable, str(root / "scripts/benchmark_model_tiers.py"), tier],
                            cwd=root,
                            stdout=log,
                            stderr=subprocess.STDOUT,
                            timeout=3600,
                        )
                        code = process.returncode
                    except subprocess.TimeoutExpired:
                        code = 124
                phase = "verified" if code == 0 else "waiting_for_idle" if code == 75 else "failed"
                state["tiers"][tier].update(phase=phase, exit_code=code, checked_at=utc_now())
                save()
                print(json.dumps({"tier": tier, "phase": phase, "exit_code": code}), flush=True)
            done = all(
                state["tiers"].get(tier, {}).get("phase") in {"verified", "failed"}
                for tier in TIERS
            )
            state["phase"] = "complete" if done else "waiting"
            save()
            if done or not args.watch:
                break
            time.sleep(30)
    if any(row.get("phase") == "failed" for row in state["tiers"].values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
