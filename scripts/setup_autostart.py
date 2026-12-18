"""Enable JARVIS at user login without replacing an unrelated service or starting inference."""

import argparse
import os
import subprocess
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--disable", action="store_true", help="Disable login startup; leave a running server alone"
    )
    args = parser.parse_args()
    source = Path(__file__).resolve().parent / "systemd/jarvis.service"
    target = Path.home() / ".config/systemd/user/jarvis.service"
    if args.disable:
        subprocess.run(["systemctl", "--user", "disable", "jarvis.service"], check=True)
        return
    root = source.parents[2]
    if root != Path.home() / "Desktop/jarvis-local":
        raise ValueError(
            "This service template expects ~/Desktop/jarvis-local; adjust its paths for another installation"
        )
    data = source.read_bytes()
    if target.is_symlink() or (target.exists() and target.read_bytes() != data):
        raise FileExistsError(
            "An existing jarvis.service differs; preserve and review it before installing this template"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        with target.open("xb") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(data)
    home = Path.home() / ".local/share/jarvis"
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    log = home / "service.log"
    if log.is_symlink():
        raise ValueError("Service log must not be a symlink")
    with log.open("a") as output:
        os.fchmod(output.fileno(), 0o600)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "jarvis.service"], check=True)
    print(
        "JARVIS login startup enabled. Start it with systemctl --user start jarvis after stopping any existing server."
    )


if __name__ == "__main__":
    main()
