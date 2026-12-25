"""Make a private offline model worker bundle from a dedicated *public* key.

Does not connect, install files, edit SSH settings or generate private keys.
"""

import argparse
import base64
import hashlib
import ipaddress
import json
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
SMALL_CPU = {"tiny2": "2B", "tiny4": "4B"}
REASONING_CPU = {
    "qwen4-35-iq4-cpu": "Qwen 4 35B A3B SC117 UD-IQ4_XS CPU",
    "horizon": "K2 Horizon 3.7B",
    "horizon-heretic": "K2 Horizon 3.7B Heretic",
    "horizon7-heretic": "K2 Horizon 7B Heretic",
    "gemma12-heretic": "Gemma 4 12B Heretic",
    "cascade30-heretic": "Nemotron Cascade 3 30B A3B Heretic Q4_0_L CPU (experimental)",
}
PROFILES = ("cpu", "nine", "qwen4-35-iq3", *SMALL_CPU, *REASONING_CPU)
NETWORKS = [ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


def contents(name, target, expires, public, *, profile="cpu", protection=False):
    if type(protection) is not bool:
        raise ValueError("Choose whether to include PC protection checks")
    if profile not in PROFILES:
        raise ValueError("Choose one of " + ", ".join(PROFILES))
    weights = "nine" if profile in ("cpu", "nine") else profile
    limits = (
        b"[Service]\nCPUQuota=390%\nMemoryHigh=4G\nMemoryMax=5G\n"
        if profile in SMALL_CPU
        else b"[Service]\nCPUQuota=300%\nMemoryHigh=11G\nMemoryMax=14G\n"
    )
    if profile == "qwen4-35-iq3":
        limits = b"[Service]\nCPUQuota=650%\nMemoryHigh=18G\nMemoryMax=20G\nMemorySwapMax=0\n"
    if profile in REASONING_CPU:
        high, maximum = {
            "horizon7-heretic": ("10G", "11G"),
            "gemma12-heretic": ("10G", "11520M"),
            "cascade30-heretic": ("24G", "26G"),
            "qwen4-35-iq4-cpu": ("24G", "26G"),
        }.get(profile, ("7G", "8G"))
        limits = (
            f"[Service]\nCPUQuota=390%\nMemoryHigh={high}\nMemoryMax={maximum}\nMemorySwapMax=0\n"
        ).encode()
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,25}", name) or name in {
        "local",
        "laptop",
        "iphone",
        "auto",
        "synthesis",
    }:
        raise ValueError("Choose a distinct lowercase worker ID")
    user, _, address = target.partition("@")
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user) or not any(
        ipaddress.IPv4Address(address) in net for net in NETWORKS
    ):
        raise ValueError("Provide a verified user@private-IPv4 target")
    if not time.time() < expires < 4102444800:
        raise ValueError("Provide a future UTC expiry before 2100")
    fields = public.strip().split()
    if len(public.strip().splitlines()) != 1 or len(fields) < 2 or fields[0] != "ssh-ed25519":
        raise ValueError("Use one dedicated Ed25519 .pub line without options")
    blob = base64.b64decode(fields[1], validate=True)
    if len(blob) != 51 or not blob.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20"):
        raise ValueError("Invalid Ed25519 public key")
    key = base64.b64encode(blob).decode()
    deadline = datetime.fromtimestamp(expires, UTC).strftime("%Y%m%d%H%M%SZ")
    command = r"/usr/bin/python3 -I \"$HOME/.local/share/jarvis-agent/worker.py\" request"
    authorization = (
        f'restrict,expiry-time="{deadline}",command="{command}" ssh-ed25519 {key} jarvis-{name}\n'
    )
    registration = dict(
        id=name, label=name, profile=profile, enabled=False, target=target, expires=expires
    )
    fingerprint = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    manifest = {
        "state": "planned",
        "registration": registration,
        "worker_key": f"SHA256:{fingerprint}",
        "laptop_registry_files": [f"{name}.key", f"{name}.json"],
        "worker_files_under_jarvis_agent": [
            "worker.py",
            "profile",
            "runtime/llama-server",
            *(
                [f"models/{weights}-0000{n}-of-00002.gguf" for n in (1, 2)]
                if profile in ("qwen4-35-iq3", "qwen4-35-iq4-cpu")
                else [f"models/{weights}.gguf"]
            ),
            *(
                ["models/horizon.jinja"]
                if profile in ("horizon-heretic", "horizon7-heretic")
                else []
            ),
        ],
        "worker_user_units": ["jarvis-agent.service", "jarvis-agent.service.d/limits.conf"],
        "authorization": "one exact line from worker/authorized_key",
    }
    optional = {}
    if protection:
        helper = SOURCE.parents[1] / "src/jarvis/defense_posture.py"
        optional["worker/defense_posture.py"] = helper.read_bytes()
        manifest["worker_files_under_jarvis_agent"].append("defense_posture.py")
    return {
        **optional,
        "deployment.manifest.json": (json.dumps(manifest, indent=2) + "\n").encode(),
        f"{name}.json": (json.dumps(registration, indent=2) + "\n").encode(),
        "worker/authorized_key": authorization.encode(),
        "worker/profile": f"{profile} {expires}\n".encode(),
        "worker/limits.conf": limits,
        "worker/check_key.py": (SOURCE / "check_key.py").read_bytes(),
        "worker/worker.py": (SOURCE / "worker.py").read_bytes(),
        "worker/jarvis-agent.service": (SOURCE / "jarvis-agent.service").read_bytes(),
    }


def stage(folder, files):
    folder.mkdir(mode=0o700)  # Fail closed on any existing path, including symlinks.
    (folder / "worker").mkdir(mode=0o700)
    checks = []
    for name, data in files.items():
        path = folder / name
        path.write_bytes(data)
        path.chmod(0o600)
        if path.parent == folder / "worker":
            checks.append(f"{hashlib.sha256(data).hexdigest()}  {path.name}\n")
    (folder / "worker/SHA256SUMS").write_text("".join(checks))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument(
        "--profile",
        choices=PROFILES,
        default="cpu",
        help=(
            "Qwen3.5 9B Q4 on CPU (cpu, default) or NVIDIA GPU (nine, requires CUDA). "
            "Qwen 4 35B SC117 UD-IQ4_XS (qwen4-35-iq4-cpu, requires both shards). "
            "Qwen 4 35B GSQ-RCO IQ3_S (qwen4-35-iq3, requires CUDA and both shards). "
            "For Heretic Q4_K_M on CPU, use tiny2 for 2B or tiny4 for 4B. "
            "For K2 Horizon 3.7B on CPU, choose horizon or horizon-heretic. "
            "K2 Horizon 7B Heretic on CPU (horizon7-heretic). "
            "Gemma 4 12B Heretic on CPU (gemma12-heretic). "
            "Experimental Nemotron Cascade 3 30B A3B Heretic on CPU (cascade30-heretic)."
        ),
    )
    parser.add_argument(
        "--protection",
        action="store_true",
        help="Include the optional read-only Security Center host check for this PC.",
    )
    parser.add_argument("--until", required=True, help="UTC YYYY-MM-DDTHH:MM:SSZ")
    parser.add_argument("--public-key", type=Path, required=True)
    parser.add_argument(
        "--out", type=Path, required=True, help="New directory under private staging"
    )
    args = parser.parse_args()
    os.umask(0o077)
    try:
        deadline = datetime.strptime(args.until, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        if args.public_key.suffix != ".pub" or args.public_key.stat().st_size > 8192:
            raise ValueError("Expected a dedicated .pub file")
        files = contents(
            args.id,
            args.target,
            int(deadline.timestamp()),
            args.public_key.read_text(),
            profile=args.profile,
            protection=args.protection,
        )
        stage(args.out, files)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    label = f"{SMALL_CPU[args.profile]} Heretic Q4_K_M" if args.profile in SMALL_CPU else "9B"
    title = REASONING_CPU.get(args.profile, f"Qwen3.5 {label}")
    print(f"Staged paused {title} registration for {args.id} (profile: {args.profile}).")
    print("Only the worker/ subdirectory goes to the worker.")


if __name__ == "__main__":
    main()
