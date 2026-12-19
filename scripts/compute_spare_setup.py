#!/usr/bin/env python3
"""Install or revoke optional, verified laptop executables. Never launches a job."""

import argparse
import contextlib
import fcntl
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
import compute_gpu_sample as gpu  # noqa: E402

from jarvis import compute_nodes  # noqa: E402
from jarvis import compute_spare as spare  # noqa: E402


def setup(root, xmrig=None, wildrig=None):
    if os.geteuid() == 0 or (wildrig and not xmrig):
        raise ValueError("Use your own account and enable CPU before GPU.")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    compute_nodes.private(root, True)
    folder = root / "spare"
    with contextlib.ExitStack() as stack:
        lock = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(folder):
            compute_nodes.private(folder, True)
            if not {p.name for p in folder.iterdir()} <= set(spare.BINARIES):
                raise ValueError("Unexpected laptop files.")
            for p in folder.iterdir():
                spare.binary_info(p, p.name, verify=True)
        if not xmrig:
            if folder.exists():
                for name in spare.BINARIES:
                    path = folder / name
                    if os.path.lexists(path):
                        spare.binary_info(path, name, verify=True)
                        path.unlink()
                folder.rmdir()
            return
        work = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=root)))
        if (
            not stat.S_ISREG(xmrig.lstat().st_mode)
            or xmrig.stat().st_size != spare.BINARIES["xmrig"][0]
        ):
            raise ValueError("Use XMRig 6.27.0 Linux x64 static.")
        dst = work / "xmrig"
        with xmrig.open("rb") as src, dst.open("xb") as output:
            shutil.copyfileobj(src, output, 1 << 20)
            os.fchmod(output.fileno(), 0o500)
        if wildrig:
            gpu.prepare_wildrig(wildrig, work)
        jobs = list(work.iterdir())
        for job in jobs:
            spare.binary_info(job, job.name, verify=True)
        if not folder.exists():
            work.rename(folder)
        else:
            for job in jobs:
                dest = folder / job.name
                if not dest.exists():
                    os.link(job, dest)
                    job.unlink()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("enable", "disable"))
    parser.add_argument("--xmrig", type=Path)
    parser.add_argument("--wildrig", type=Path)
    args = parser.parse_args()
    if (args.action == "enable") != (args.xmrig is not None) or (
        args.action == "disable" and args.wildrig
    ):
        parser.error("Supply --xmrig and optional --wildrig for enable only.")
    home = Path(os.getenv("JARVIS_HOME", "~/.local/share/jarvis")).expanduser().resolve()
    try:
        setup(home / "compute-hub", args.xmrig, args.wildrig)
    except (OSError, ValueError):
        parser.exit(
            1, "Check private Compute files and original release digests. No jobs started.\n"
        )
    print(f"Laptop option {args.action}d. No job started.")


if __name__ == "__main__":
    main()
