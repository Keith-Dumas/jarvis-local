"""Offline smoke test using installed tools in a separate disposable Linux user namespace."""

import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KITS = Path.home() / ".local/share/jarvis-kits"
HOME = "/tmp/fixture-home"
UID = "21344"
# Static commands, no shell interpolation of operator input.
CHECK = """
umask 077
test "$(id -un)" = fixture
test "$(id -u)" = 21344
test ! -e .config/model-chat
test ! -e .local/share/jarvis
run_setup() { /usr/bin/python3 -IB /app/scripts/setup_extras.py "$@"; }
for act in install doctor remove; do run_setup "$act" ask; done
for act in install doctor upgrade remove; do
    run_setup "$act" minecraft --jdk /vendor/jdk-25 --cache /vendor
done
for act in upgrade doctor remove; do run_setup "$act" blender; done
test -x .local/share/jarvis-kits/blender-5.2.6/blender
test ! -f .local/share/jarvis-kits/starters/scene/Grove.obj
test ! -f .local/share/jarvis-kits/starters/mod/HelloMod.java
for component in studio guest; do
    if run_setup install "$component"; then exit 1; fi
done
test ! -e .config/systemd/user
echo "Isolated account checks passed."
"""


def main():
    args = [
        "/usr/bin/bwrap",
        "--unshare-all",
        "--uid",
        UID,
        "--gid",
        UID,
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--symlink",
        "usr/bin",
        "/bin",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--dir",
        HOME,
        "--chdir",
        HOME,
        "--clearenv",
        "--setenv",
        "PATH",
        "/usr/bin:/bin",
        "--setenv",
        "HOME",
        HOME,
        "--setenv",
        "LANG",
        "C.UTF-8",
        "--setenv",
        "GSETTINGS_BACKEND",
        "keyfile",
    ]
    for path in ("/etc/ld.so.cache", "/etc/fonts", "/etc/java-25-openjdk", "/etc/localtime"):
        args.extend(["--ro-bind-try", path, path])
    for source in (
        "src/jarvis",
        "scripts/setup_extras.py",
        "scripts/extras_scene.py",
        "scripts/extras_starters.py",
        "scripts/ask_desktop.py",
        "scripts/ask_desktop_setup.py",
        "scripts/jarvis_agents.py",
    ):
        args.extend(["--ro-bind", ROOT / source, "/app/" + source])
    for name in ("jdk-25", "fabric-loader-0.20.1.jar", "forge-libs"):
        args.extend(["--ro-bind", KITS / name, "/vendor/" + name])
    args.extend(
        ["--ro-bind", KITS / "blender-5.2.6", HOME + "/.local/share/jarvis-kits/blender-5.2.6"]
    )
    with tempfile.TemporaryDirectory() as temp:
        for name, row in (
            ("passwd", f"fixture:x:{UID}:{UID}:Sample:{HOME}:/bin/bash"),
            ("group", f"fixture:x:{UID}:"),
        ):
            path = Path(temp) / name
            path.write_text(row + "\n")
            args.extend(["--ro-bind", path, "/etc/" + name])
        subprocess.run(
            [*args, "--", "/bin/bash", "-euo", "pipefail", "-c", CHECK],
            stdin=subprocess.DEVNULL,
            timeout=240,
            check=True,
        )


if __name__ == "__main__":
    main()
