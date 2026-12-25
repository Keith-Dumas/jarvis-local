#!/usr/bin/env python3
"""Install JARVIS Local into a new .venv beside this script, without administrator access."""

import argparse
import importlib.util
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# Only the Python helpers used by the hub at runtime. Operator setup tools
# remain in the source checkout. No executable downloads or user settings.
COMPUTE_HELPERS = (
    "spare_cpu.py",
    "pool_session.py",
    "spare_gpu.py",
    "gpu_session.py",
    "gpu_benchmark.py",
)


class InstallError(Exception):
    pass


def _stage(root, target):
    """Build away from existing build artifacts and user folders."""
    package = root / "src" / "jarvis"
    assets = package / "static"
    for path in (
        root / "pyproject.toml",
        root / "README.md",
        root / "LICENSE",
        *(root / "deploy/compute" / name for name in COMPUTE_HELPERS),
        *package.rglob("*.py"),
        *(p for p in assets.iterdir() if p.suffix in {".html", ".js", ".css", ".svg"}),
    ):
        if path.resolve() != path or not stat.S_ISREG(path.lstat().st_mode):
            raise InstallError("Unexpected source link or special file. Use a fresh release.")
        dest = target / path.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)


def _run(args, scratch, failure):
    # Keep the operator's pip settings, credentials, Python paths and JARVIS
    # data out of this process. Never echo subprocess logs or a private URL.
    try:
        subprocess.run(
            args,
            cwd=scratch,
            env={
                "HOME": str(scratch),
                "TMPDIR": str(scratch),
                "PATH": os.defpath,
                "PIP_CONFIG_FILE": os.devnull,
                "PIP_DISABLE_PIP_VERSION_CHECK": "1",
                "PIP_NO_INPUT": "1",
                "PIP_NO_CACHE_DIR": "1",
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=300,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError(failure) from exc


def install(root, wheelhouse=None, dry_run=False, *, compute_payout=False):
    if sys.platform != "linux" or sys.version_info < (3, 11):
        raise InstallError("Use Linux with Python 3.11 or newer.")
    if not all(importlib.util.find_spec(name) for name in ("venv", "ensurepip")):
        raise InstallError("Install your distribution’s Python venv package including ensurepip.")
    import tomllib

    manifest = root / "pyproject.toml"
    if not all(
        (root / name).is_file() and (root / name).resolve() == root / name
        for name in (
            "pyproject.toml",
            "README.md",
            "LICENSE",
            "src/jarvis/__init__.py",
            "src/jarvis/cli.py",
            "src/jarvis/web.py",
            "src/jarvis/static/index.html",
            *("deploy/compute/" + name for name in COMPUTE_HELPERS),
        )
    ):
        raise InstallError("Extract the complete JARVIS source release before installing.")
    assets = root / "src/jarvis/static"
    html = (assets / "index.html").read_text(encoding="utf-8")
    references = re.findall(r"""\b(?:src|href)=["']/([a-zA-Z0-9_.-]+\.(?:css|js))["']""", html)
    if not all(
        (assets / name).is_file() and (assets / name).resolve() == assets / name
        for name in references
    ):
        raise InstallError("The web interface is incomplete. Extract the complete source release.")
    project = tomllib.loads(manifest.read_text(encoding="utf-8")).get("project", {})
    if project.get("name") != "jarvis-local" or not project.get("version"):
        raise InstallError("Unexpected project. Use a verified JARVIS Local release.")
    venv = root / ".venv"
    if os.path.lexists(venv):
        raise InstallError("An existing .venv is protected. Install in a fresh project folder.")
    if os.pathsep in str(venv):
        raise InstallError("Choose an installation path without the path separator character.")
    wheel_args = []
    if wheelhouse is not None:
        if not wheelhouse.is_dir():
            raise InstallError("Choose a local directory containing compatible dependency wheels.")
        wheel_args = ["--no-index", "--find-links", str(wheelhouse.resolve())]
    print(
        "Plan to create .venv and install JARVIS Local with dependency wheels from "
        + ("the local wheelhouse." if wheel_args else "PyPI.")
    )
    print("Leaves personal files alone. No model downloads, inbox scans or server startup.")
    if compute_payout:
        print("Include the optional Polygon address checksum dependency. No mining is enabled.")
    if dry_run:
        print("Dry run complete. Nothing was written or downloaded.")
        return
    with tempfile.TemporaryDirectory(prefix="jarvis-install-") as tmp:
        scratch = Path(tmp).resolve()
        source = scratch / "source"
        _stage(root, source)
        # Exclusive reservation. venv must be built in its final directory
        # because the generated launchers contain absolute interpreter paths.
        venv.mkdir(mode=0o700)
        info = venv.lstat()
        python = venv / "bin/python"
        try:
            print("Creating the Python environment…", flush=True)
            _run(
                [sys.executable, "-I", "-m", "venv", venv],
                scratch,
                "Could not create .venv. Check the Python venv package and available disk space.",
            )
            print("Installing application and dependencies…", flush=True)
            pip = [python, "-I", "-m", "pip"]
            requirement = str(source) + "[compute-payout]" if compute_payout else source
            _run(
                [*pip, "install", "--only-binary=:all:", *wheel_args, requirement],
                scratch,
                "Install failed. Check wheel compatibility, build dependencies and "
                + ("the local wheelhouse." if wheel_args else "access to PyPI."),
            )
            _run([*pip, "check"], scratch, "Dependency verification failed.")
            _run(
                [
                    python,
                    "-I",
                    "-c",
                    "import jarvis, PIL.Image, ijson, pypdf, sys; "
                    "from jarvis import cli, web; "
                    "sys.exit(jarvis.__version__ != sys.argv[1] or not all("
                    "(web._STATIC / name).is_file() for name in web._ASSETS))",
                    project["version"],
                ],
                scratch,
                "Application version, dependencies or web interface check failed.",
            )
            _run(
                [
                    python,
                    "-I",
                    "-c",
                    "import sys; from jarvis.compute_spare import helper_directory; "
                    "root = helper_directory(); "
                    "sys.exit(not all((root / name).is_file() for name in sys.argv[1:]))",
                    *COMPUTE_HELPERS,
                ],
                scratch,
                "The application is missing Compute helpers.",
            )
            if compute_payout:
                _run(
                    [python, "-I", "-c", "from Cryptodome.Hash import keccak"],
                    scratch,
                    "The optional Polygon address checksum dependency is unavailable.",
                )
            _run([venv / "bin/jarvis", "--version"], scratch, "Launcher verification failed.")
        except (InstallError, KeyboardInterrupt):
            # A pre-existing or replaced directory must never be removed.
            if os.path.lexists(venv) and os.path.samestat(info, venv.lstat()):
                shutil.rmtree(venv)
            raise
    print("JARVIS Local is installed. From this folder, start with automatic imports paused.")
    print("JARVIS_IMPORT_WATCH=0 .venv/bin/jarvis serve --open")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Check prerequisites only.")
    parser.add_argument(
        "--wheelhouse", type=Path, help="Install offline from trusted local wheels."
    )
    parser.add_argument(
        "--compute-payout",
        action="store_true",
        help="Include optional Polygon address checksum support. Mining stays off.",
    )
    args = parser.parse_args()
    os.umask(0o077)
    try:
        install(ROOT, args.wheelhouse, args.dry_run, compute_payout=args.compute_payout)
    except InstallError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print("Check the release files, available space and folder permissions.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Installation interrupted.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
