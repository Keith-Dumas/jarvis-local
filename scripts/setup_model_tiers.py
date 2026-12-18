"""Download and register a JARVIS tier, with resumable Ollama pulls and durable status.

Run a tier independently in a detached process for long downloads. This script
never opens the personal library or changes an already registered alias.
"""

import argparse
import fcntl
import json
import os
import time
import urllib.request

from jarvis.agent import BASE_SYSTEM_PROMPT
from jarvis.config import Settings
from jarvis.database import utc_now
from jarvis.model_tiers import PARAMETERS, TIERS


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("tier", choices=TIERS)
    args = parser.parse_args()
    settings = Settings.from_env()
    profile = TIERS[args.tier]
    parameters = {**PARAMETERS, **profile.get("parameters", {})}
    state_dir = settings.home / "model-setup"
    state_dir.mkdir(mode=0o700, exist_ok=True)
    destination = state_dir / (args.tier + ".json")

    def status(phase, **details):
        state = {"tier": args.tier, **profile, "phase": phase, "updated_at": utc_now(), **details}
        temporary = destination.with_suffix(".tmp")
        with temporary.open("w") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(state, stream, indent=2)
        temporary.replace(destination)
        print(json.dumps(state), flush=True)

    def request(endpoint, body=None, timeout=60):
        return urllib.request.urlopen(
            urllib.request.Request(
                settings.ollama_url + "/api/" + endpoint,
                data=json.dumps(body).encode() if body is not None else None,
                headers={"Content-Type": "application/json"},
            ),
            timeout=timeout,
        )

    with (state_dir / (args.tier + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with request("tags") as response:
                installed = {item["name"] for item in json.load(response)["models"]}
            if profile["model"] in installed:
                status("installed", detail="Existing alias preserved")
                return
            if profile["base"] not in installed:
                for attempt in range(1, 4):
                    status("downloading", attempt=attempt)
                    try:
                        last = 0
                        with request(
                            "pull", {"model": profile["base"], "stream": True}, 1800
                        ) as response:
                            success = False
                            for line in response:
                                item = json.loads(line)
                                if item.get("error"):
                                    raise RuntimeError(item["error"])
                                now = time.monotonic()
                                if now - last >= 30 or item.get("status") == "success":
                                    status(
                                        "downloading",
                                        attempt=attempt,
                                        **{
                                            key: item[key]
                                            for key in ("status", "completed", "total")
                                            if key in item
                                        },
                                    )
                                    last = now
                                success = item.get("status") == "success"
                            if not success:
                                raise RuntimeError("Download ended before verification completed")
                        break
                    except (OSError, RuntimeError) as exc:
                        if attempt == 3:
                            raise
                        status("retrying", error=str(exc), attempt=attempt)
                        time.sleep(5)
            status("registering")
            with request(
                "create",
                {
                    "model": profile["model"],
                    "from": profile["base"],
                    "parameters": parameters,
                    "system": BASE_SYSTEM_PROMPT,
                    "stream": False,
                },
                300,
            ) as response:
                result = json.load(response)
                if result.get("status") != "success":
                    raise RuntimeError(result.get("error", "Model registration did not complete"))
            status("installed", parameters=parameters, runtime_verified=False)
        except Exception as exc:
            status("error", error=str(exc))
            raise


if __name__ == "__main__":
    main()
