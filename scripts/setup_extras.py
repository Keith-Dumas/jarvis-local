#!/usr/bin/env python3
"""Check or set up one optional JARVIS component on Linux. Default is read-only."""

import argparse
import ctypes
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "src"), str(HERE)]
import extras_starters as starter  # noqa: E402

from jarvis.mod_compile import _HASHES  # noqa: E402

CHOICES = ("ask", "studio", "guest", "minecraft", "blender")
KITS = ".local/share/jarvis-kits/"
UNITS = ".config/systemd/user/"
BLENDER = "blender-5.2.6"
TAR = BLENDER + "-linux-x64.tar.xz"
BLENDER_SHA = "cb46b4a3f2cb033e4a1813d024ca5b184bd8738194e5aca8e6d313cd8a4cde4e"
FABRIC = "fabric-loader-0.20.1.jar"
STANDARD = Path("/usr/lib/jvm/java-25-openjdk-amd64")
TARGETS = {
    "studio": [UNITS + "frame-studio.service"],
    "guest": [UNITS + "model-chat.service"],
    "minecraft": [KITS + "jdk-25", *[KITS + name for name in _HASHES], KITS + "starters/mod"],
    "blender": [KITS + BLENDER, KITS + "starters/scene"],
}
STUDIO = """[Unit]
Description=JARVIS Frame Studio (local)
After=graphical-session.target
PartOf=graphical-session.target

[Service]
Type=simple
WorkingDirectory=%h/.local/share/{folder}
ExecStart=%h/.local/share/{folder}/venv/bin/python %h/.local/share/{folder}/server.py
Environment=PYTHONNOUSERSITE=1 HF_HUB_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1
UMask=0077
KillMode=mixed
TimeoutStopSec=55
NoNewPrivileges=yes
Restart=on-failure
RestartSec=5
"""
GUEST = """[Unit]
Description=JARVIS Model Chat temporary guest relay
After=jarvis.service

[Service]
Type=exec
RuntimeDirectory=model-chat
RuntimeDirectoryMode=0700
WorkingDirectory=%h/Desktop/model-chat
ExecStart=/usr/bin/python3 -IB %h/Desktop/model-chat/relay/bridge.py
UMask=0077
NoNewPrivileges=yes
RestrictSUIDSGID=yes
LimitCORE=0
MemorySwapMax=0
StandardOutput=null
StandardError=null
MemoryMax=180M
TasksMax=32
RuntimeMaxSec=4h
TimeoutStopSec=10
KillMode=mixed
Restart=no
"""


def require(ok, message):
    if not ok:
        raise ValueError(message)


def destination(home, relative):
    path = home / relative
    require(
        path.resolve(strict=False) == path and path.is_relative_to(home),
        "Linked installation path. Left unchanged.",
    )
    parent = path.parent
    while parent != home:
        if parent.exists():
            info = parent.stat()
            require(
                stat.S_ISDIR(info.st_mode)
                and info.st_uid == os.getuid()
                and not info.st_mode & 0o022,
                "Check ownership and write permissions on installation directories.",
            )
        parent = parent.parent
    return path


def require_asset(path, *, directory=False, executable=False, system=False):
    info = path.lstat()
    owners = (0, os.getuid()) if system else (os.getuid(),)
    valid = (
        stat.S_ISDIR(info.st_mode)
        if directory
        else stat.S_ISREG(info.st_mode) and info.st_size > 0 and info.st_nlink == 1
    )
    require(
        valid
        and info.st_uid in owners
        and not info.st_mode & 0o022
        and path.resolve() == path
        and (not executable or os.access(path, os.X_OK)),
        "Check permissions, ownership or links on " + path.name + ".",
    )


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fingerprint(path):
    # Include nested names and permissions, without following internal links.
    result = hashlib.sha256()
    pending = [path]
    while pending:
        item = pending.pop()
        info = item.lstat()
        if stat.S_ISDIR(info.st_mode):
            pending.extend(sorted(item.iterdir()))
            content = "dir"
        elif stat.S_ISLNK(info.st_mode):
            content = "link:" + os.readlink(item)
        else:
            require(
                stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                "Unexpected special or shared file.",
            )
            content = digest(item)
        result.update(
            json.dumps([str(item.relative_to(path)), info.st_mode, info.st_uid, content]).encode()
        )
    return result.hexdigest()


def rename(src, dst):
    # Refuse collisions even if another installer or a user filled the path.
    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)
    require(renameat2 is not None, "Linux renameat2 is required.")
    if renameat2(-100, os.fsencode(src), -100, os.fsencode(dst), 1):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def transfer(src, dst, checksum, limit):
    with dst.open("xb") as out:
        while chunk := src.read(1024**2):
            limit -= len(chunk)
            require(limit >= 0, "Download exceeded the expected size.")
            out.write(chunk)
    require(digest(dst) == checksum, "Checksum mismatch. Discard this copy and check its source.")


def url(name):
    if name == TAR:
        return "https://download.blender.org/release/Blender5.2/" + TAR
    if name == FABRIC:
        return "https://maven.fabricmc.net/net/fabricmc/fabric-loader/0.20.1/" + name
    release = Path(name).stem.replace("26.4.1-68.0.2", "26.4.1-68.0.1")
    return f"https://maven.minecraftforge.net/net/minecraftforge/javafmllanguage/{release}/javafmllanguage-{release}.jar"


def download(opts, name, dst):
    checksum, limit = (BLENDER_SHA, 1024**3) if name == TAR else (_HASHES[name], 2 * 1024**2)
    if opts.cache:
        source = opts.cache / name
        require(source.is_file(), "Missing cached file " + name + ".")
        with source.open("rb") as src:
            transfer(src, dst, checksum, limit)
    else:
        require(opts.fetch, "Supply --cache DIR or use --fetch for verified vendor downloads.")
        # Maven requires a client identity. Send only the application name and purpose.
        request = urllib.request.Request(
            url(name), headers={"User-Agent": "JARVIS-Local/3.1 (optional tools installer)"}
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as src:
                require(src.url.startswith("https://"), "Use HTTPS for downloads.")
                transfer(src, dst, checksum, limit)
        except urllib.error.HTTPError as error:
            error.close()
            raise ValueError(
                f"Download failed for {name} (HTTP {error.code}). Retry or use --cache."
            ) from None
        except (urllib.error.URLError, TimeoutError):
            raise ValueError(
                f"Could not reach the publisher for {name}. Retry or use --cache."
            ) from None


def service(home, component, opts):
    if component == "guest":
        base = home / "Desktop/model-chat"
        for name in ("manage.py", "relay/bridge.py", "relay/model.py", "relay/live_sessions.py"):
            require_asset(base / name)
        require_asset(base, directory=True)
        require_asset(base / "relay", directory=True)
        return GUEST
    folder = opts.studio_folder
    if folder is None and opts.action == "doctor":
        # Older installations used several directory names. Read only the one
        # literal WorkingDirectory setting, never evaluate unit commands or variables.
        unit = home / TARGETS["studio"][0]
        require(unit.stat().st_size <= 32768, "Check your Frame Studio service.")
        match = re.search(
            r"^WorkingDirectory=(?:%h|"
            + re.escape(str(home))
            + r")/\.local/share/([a-zA-Z0-9_-]+)$",
            unit.read_text(),
            re.M,
        )
        if match:
            folder = match[1]
    if folder is None:
        folder = "frame-studio"
    require(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", folder),
        "Choose the installed directory name inside ~/.local/share.",
    )
    base = home / ".local/share" / folder
    require_asset(base, directory=True)
    for name in ("server.py", "engine.py", "jobs.py", "ComfyUI/main.py"):
        require_asset(base / name)
    require(os.access(base / "venv/bin/python", os.X_OK), "Missing studio virtual environment.")
    return STUDIO.format(folder=folder)


def valid(path, relative):
    if relative.startswith(UNITS):
        require_asset(path)
        return
    name = relative.removeprefix(KITS)
    if name in _HASHES:
        require_asset(path)
        require(
            path.stat().st_size <= 2 * 1024**2 and digest(path) == _HASHES[name],
            "Incorrect checksum for " + name + ".",
        )
        return
    require_asset(path, directory=True)
    if name == BLENDER:
        require_asset(path / "blender", executable=True)
    elif name == "jdk-25":
        require_asset(path / "bin", directory=True)
        for tool in ("javac", "jar", "java"):
            require_asset(path / "bin" / tool, executable=True)
        require((path / "lib/modules").is_file(), "Use a complete JDK 25.")
    else:
        files = (
            ("HelloMod.java", "fabric.mod.json", "hello-fabric.jar")
            if name.endswith("/mod")
            else ("Grove.obj", "Grove.blend")
        )
        for f in (*files, "README.md"):
            require_asset(path / f)


def prepare(opts, home, missing, stage):
    def source(rel):
        return (stage if rel in missing else home) / rel

    for rel in missing:
        target = stage / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        name = rel.removeprefix(KITS)
        if rel.startswith(UNITS):
            target.write_text(service(home, opts.component, opts))
        elif name == "jdk-25":
            java = opts.jdk.resolve()
            require_asset(java, directory=True, system=True)
            require_asset(java / "bin/javac", executable=True, system=True)
            require(
                not stage.is_relative_to(java)
                and re.search(r'^JAVA_VERSION="25[."]', (java / "release").read_text(), re.M),
                "Provide a complete OpenJDK 25 with --jdk.",
            )
            shutil.copytree(java, target, symlinks=True)
        elif name in _HASHES:
            download(opts, name, target)
        elif name == BLENDER:
            require(
                hasattr(tarfile, "data_filter"),
                "Update Python to a release with tarfile.data_filter.",
            )
            archive = stage / TAR
            download(opts, TAR, archive)
            with tarfile.open(archive, "r:xz") as tar:
                tar.extractall(stage, filter="data")
            rename(stage / TAR.removesuffix(".tar.xz"), target)
        elif name == "starters/scene":
            starter.scene(target, source(KITS + BLENDER) / "blender")
        else:
            starter.mod(target, source(KITS + "jdk-25") / "bin/javac", source(KITS + FABRIC))
        valid(target, rel)


def inactive(name):
    result = subprocess.run(
        ["/usr/bin/systemctl", "--user", "show", name, "-p", "ActiveState", "--value"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=10,
    )
    require(
        result.returncode == 0 and result.stdout.strip() in (b"inactive", b"failed"),
        "Stop the service first in the desktop session. No active services were changed.",
    )


def setup(home, opts):
    action, component = opts.action, opts.component
    if component == "ask":
        if action != "remove":
            for filename in ("ask_desktop_setup.py", "ask_desktop.py", "jarvis_agents.py"):
                require_asset(HERE / filename)
            check = subprocess.run(
                [
                    "/usr/bin/python3",
                    "-IB",
                    "-c",
                    "import gi;gi.require_version('Gtk','4.0');gi.require_version('Adw','1');"
                    "from gi.repository import Gtk,Adw;"
                    "raise SystemExit(Gtk.check_version(4,10,0) is not None or "
                    "(Adw.get_major_version(),Adw.get_minor_version()) < (1,5))",
                ],
                timeout=10,
                stderr=subprocess.DEVNULL,
            )
            require(
                check.returncode == 0, "Install PyGObject, GTK 4.10 and libadwaita 1.5 or newer."
            )
        job = subprocess.run(
            [
                "/usr/bin/python3",
                "-IB",
                HERE / "ask_desktop_setup.py",
                {"doctor": "check", "upgrade": "install"}.get(action, action),
            ],
            timeout=20,
        )
        require(job.returncode == 0, "Check the GNOME session, GTK 4 and shortcut settings.")
        return
    paths = {key: destination(home, key) for key in TARGETS[component]}
    receipt = destination(home, ".local/state/jarvis-extras/" + component + ".json")
    owned = {}
    before = None
    if receipt.exists():
        require_asset(receipt)
        require(receipt.stat().st_size < 8192, "Check the installer receipt.")
        before = receipt.read_bytes()
        owned = json.loads(before)
        require(
            isinstance(owned, dict) and owned.keys() <= paths.keys(),
            "Invalid installation receipt.",
        )
    if action == "remove":
        if not owned:
            print("No installer-owned files. Existing installation left alone.")
            return
        for key in owned:
            path = paths[key]
            if path.exists():
                require(fingerprint(path) == owned[key], "Modified installation. Kept all files.")
                if key.startswith(UNITS):
                    inactive(path.name)
        # Move into a private directory, then recheck before discarding it. A
        # failed rollback keeps the quarantined original, even after a name race.
        stash = Path(tempfile.mkdtemp(prefix="retired-", dir=receipt.parent))
        retired = {}
        try:
            for key in owned:
                path = paths[key]
                if path.exists():
                    moved = stash / str(len(retired))
                    rename(path, moved)
                    retired[key] = moved
                    require(
                        fingerprint(moved) == owned[key], "Installation changed during removal."
                    )
            require(receipt.read_bytes() == before, "Installer receipt changed.")
            receipt.unlink()
        except BaseException:
            for key, moved in retired.items():
                rename(moved, paths[key])
            stash.rmdir()
            raise
        shutil.rmtree(stash)
        print("Removed installer-owned files. User work and external dependencies are preserved.")
        return

    if component == "minecraft":
        require(
            all(os.access("/usr/bin/" + tool, os.X_OK) for tool in ("bwrap", "prlimit")),
            "Install bubblewrap and util-linux to use the workshop.",
        )
    missing = []
    for key, path in paths.items():
        if path.exists():
            valid(path, key)
        else:
            missing.append(key)
    if action == "doctor":
        require(not missing, "Missing " + ", ".join(missing) + ". See OPTIONAL_SETUP.md.")
        if component in ("studio", "guest"):
            service(home, component, opts)
            print("Service files found. Check models or relay configuration separately.")
        else:
            print("Installed starter and tools verified.")
        return
    if not missing:
        if component in ("studio", "guest"):
            print("Service file already present. Use doctor to verify its dependencies.")
            return
        print("Installed. Existing files were preserved.")
        return
    # Reject missing vendor inputs before copying a JDK or creating staging directories.
    for rel in missing:
        name = rel.removeprefix(KITS)
        if name in _HASHES or name == BLENDER:
            filename = TAR if name == BLENDER else name
            if opts.cache:
                require((opts.cache / filename).is_file(), "Missing cached file " + filename + ".")
            else:
                require(
                    opts.fetch, "Supply --cache DIR or use --fetch for verified vendor downloads."
                )
    receipt.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Stage all files before publishing anything. Keep pre-existing 3.1 files external.
    with tempfile.TemporaryDirectory(dir=receipt.parent) as tmp:
        stage = Path(tmp)
        prepare(opts, home, missing, stage)
        owned.update({key: fingerprint(stage / key) for key in missing})
        note = stage / "receipt.json"
        note.write_text(json.dumps(owned, sort_keys=True) + "\n")
        published = []
        try:
            for key in missing:
                dst = destination(home, key)
                dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                rename(stage / key, dst)
                published.append(key)
            if before is None:
                rename(note, receipt)
            else:
                require(receipt.read_bytes() == before, "Installer receipt changed.")
                os.replace(note, receipt)
        except BaseException:
            for key in reversed(published):
                if fingerprint(paths[key]) == owned[key]:
                    rename(paths[key], stage / key)
            raise
    print("Installed " + component + ". Existing files were preserved.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", nargs="?", choices=("doctor", "install", "upgrade", "remove"), default="doctor"
    )
    parser.add_argument("component", nargs="?", choices=CHOICES)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--cache", type=Path, help="Use only local, pinned archives")
    group.add_argument(
        "--fetch", action="store_true", help="Download pinned dependencies from their publishers"
    )
    parser.add_argument("--jdk", type=Path, default=STANDARD, help="Existing trusted JDK 25")
    parser.add_argument(
        "--studio-folder",
        help="Frame Studio folder name inside ~/.local/share",
    )
    args = parser.parse_args()
    if not args.component and args.action != "doctor":
        parser.error("Choose just one component to change.")
    if os.getuid() == 0 and args.action != "doctor":
        parser.error("Install as your normal desktop user.")
    os.umask(0o077)
    home = Path.home().resolve(strict=True)
    failed = False
    for name in [args.component] if args.component else CHOICES:
        print(name, flush=True)
        args.component = name
        try:
            lock = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                setup(home, args)
            finally:
                os.close(lock)
            if args.action != "doctor" and name in ("studio", "guest"):
                print("Run systemctl --user daemon-reload to refresh the service list.")
        except FileNotFoundError as exc:
            print("Missing", Path(exc.filename or "dependency").name + ". See OPTIONAL_SETUP.md.")
            failed = True
        except (OSError, ValueError, subprocess.SubprocessError, tarfile.TarError) as exc:
            print(
                str(exc)
                if isinstance(exc, ValueError)
                else "Could not complete setup. Check permissions, dependencies, and free space."
            )
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
