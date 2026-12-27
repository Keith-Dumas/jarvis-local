"""Install JARVIS's optional Qwen 4 weights with or without a stock checkpoint."""

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

from jarvis.inbox_organizer import no_replace
from jarvis.qwen4 import ABLITERATED_MODEL, CHECKPOINTS, MODEL, QUANT, assets

CHECKPOINT = CHECKPOINTS[ABLITERATED_MODEL]
STOCK = CHECKPOINTS[MODEL]
STAGING_PREFIX = ".qwen4-abliterated-install"


def shard_name(index):
    return f"{CHECKPOINT.stem}-{index:05d}-of-00002.gguf"


def provenance():
    return {
        "source": CHECKPOINT.source,
        "revision": CHECKPOINT.revision,
        "quant": QUANT,
        "verified_files": [
            {
                "rfilename": f"{QUANT}/{shard_name(index)}",
                "size": size,
                "lfs": {"sha256": digest},
            }
            for index, (size, digest) in enumerate(CHECKPOINT.shards, 1)
        ],
    }


def verify(path, expected):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != expected[0]:
            raise ValueError(f"Wrong file type or length for {path}")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        current = path.lstat()
        if (
            digest != expected[1]
            or not os.path.samestat(info, current)
            or (info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            != (current.st_size, current.st_mtime_ns, current.st_ctime_ns)
        ):
            raise ValueError(f"Checksum verification failed for {path}")


def remaining(path, index):
    size = CHECKPOINT.shards[index - 1][0]
    try:
        info = path.lstat()
    except FileNotFoundError:
        return size
    if not stat.S_ISREG(info.st_mode) or info.st_size > size:
        raise ValueError(f"Unexpected staged download: {path}")
    if info.st_size < size and (info.st_nlink != 1 or info.st_uid != os.getuid()):
        raise ValueError(f"Cannot safely resume a linked or unowned download: {path}")
    return size - info.st_size


def download(path, index=1):
    if not remaining(path, index):
        return
    size = CHECKPOINT.shards[index - 1][0]
    url = (
        f"https://huggingface.co/{CHECKPOINT.source}/resolve/"
        f"{CHECKPOINT.revision}/{QUANT}/{shard_name(index)}"
    )
    if shutil.which("curl") is None:
        raise FileNotFoundError("Install curl or provide both shards and use --offline.")
    print(f"Fetching missing bytes from Hugging Face for shard {index} of 2.", flush=True)
    subprocess.run(
        [
            "curl",
            "--disable",
            "--fail",
            "--location",
            "--silent",
            "--show-error",
            "--proto",
            "=https",
            "--proto-redir",
            "=https",
            "--connect-timeout",
            "30",
            "--retry",
            "3",
            "--speed-time",
            "45",
            "--speed-limit",
            "1024",
            "--max-filesize",
            str(size),
            "--continue-at",
            "-",
            "--output",
            str(path),
            url,
        ],
        check=True,
    )


def reuse_stock_shard(source, target):
    # A reflink keeps the two directory entries independent. If the filesystem
    # cannot clone data, the fallback shares the stock inode without writing it.
    if not target.exists() and not target.is_symlink():
        if not stat.S_ISREG(source.lstat().st_mode):
            raise ValueError("The stock Qwen 4 n-gram table is not a regular file")
        cloned = subprocess.run(
            ["cp", "--reflink=always", "--no-dereference", "--", str(source), str(target)],
            capture_output=True,
        )
        if cloned.returncode:
            target.unlink(missing_ok=True)
            os.link(source, target, follow_symlinks=False)
    verify(target, CHECKPOINT.shards[1])


def install(args):
    home = Path(os.environ.get("JARVIS_QWEN4_HOME", "~/.local/share/jarvis-qwen4")).expanduser()
    runner = home / "runtime/llama-server"
    if not runner.is_file() or not os.access(runner, os.X_OK):
        raise FileNotFoundError("Set up the native llama-server first. See MODEL_TOOLS.md.")
    if args.standalone:
        (home / "models").mkdir(mode=0o700, exist_ok=True)
    if not (home / "models").is_dir():
        raise FileNotFoundError(
            "No Qwen model directory. Use --standalone to fetch both shards or "
            "stage local files as described in MODEL_TOOLS.md."
        )
    models = (home / "models").resolve(strict=True)
    stock = models / STOCK.folder / f"{STOCK.stem}-00002-of-00002.gguf"
    destination = models / CHECKPOINT.folder
    staging = (args.staged_dir or models / STAGING_PREFIX).expanduser().absolute()
    if staging.parent != models or not staging.name.startswith(STAGING_PREFIX):
        raise ValueError("The staging directory must be inside the Qwen 4 models directory")
    with os.fdopen(
        os.open(
            models / ".qwen4-abliterated-install.lock",
            os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
        ),
        "ab",
    ) as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise ValueError("The Qwen 4 installer lock must be a regular file")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if destination.exists() or destination.is_symlink():
            if (
                not destination.is_symlink()
                and not (destination / "provenance.json").is_symlink()
                and assets(ABLITERATED_MODEL) is not None
            ):
                for index, info in enumerate(CHECKPOINT.shards, 1):
                    verify(destination / shard_name(index), info)
                print(f"Verified Qwen 4 variant is already installed at {destination}")
                return
            raise FileExistsError(f"Existing model directory preserved: {destination}")
        if staging.is_symlink():
            raise ValueError("The staging directory cannot be a link.")
        staging.mkdir(mode=0o700, exist_ok=True)
        info = staging.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("The staging directory must be private and owned by the current user")
        first, second = staging / shard_name(1), staging / shard_name(2)
        marker = staging / "provenance.json"
        if set(staging.iterdir()) - {first, second, marker}:
            raise ValueError(
                "Unexpected files in staging. Use a separate private staging directory."
            )
        receipt = json.dumps(provenance(), indent=2) + "\n"
        if marker.exists() or marker.is_symlink():
            if (
                not stat.S_ISREG(marker.lstat().st_mode)
                or marker.stat().st_size != len(receipt)
                or marker.read_text() != receipt
            ):
                raise FileExistsError(f"Existing provenance file preserved: {marker}")
        # Check every local prerequisite before contacting a model host.
        need_first, need_second = remaining(first, 1), remaining(second, 2)
        if args.offline and need_first:
            raise FileNotFoundError(f"Offline mode needs complete local shards in {staging}.")
        if not need_second:
            verify(second, CHECKPOINT.shards[1])
        if need_second and not second.exists():
            if stock.is_symlink() or (stock.exists() and not stock.is_file()):
                raise ValueError("Unexpected stock shard. Check the stock model directory.")
            if stock.is_file():
                print("Checking the shared stock shard locally.", flush=True)
                reuse_stock_shard(stock, second)
                need_second = 0
        if args.offline and need_second:
            raise FileNotFoundError(f"Offline mode needs complete local shards in {staging}.")
        if need_second and not args.standalone:
            raise FileNotFoundError(
                "Stock shard missing or staged shard incomplete. "
                "Use --standalone to fetch missing bytes for both shards."
            )
        needed = need_first + need_second
        if needed and shutil.disk_usage(staging).free < needed:
            raise ValueError(f"Not enough free space. Need {needed:,} bytes for model files.")
        print(f"Verifying both GGUF shards by SHA-256 in {staging}", flush=True)
        if need_first:
            download(first)
        verify(first, CHECKPOINT.shards[0])
        if need_second:
            download(second, 2)
            verify(second, CHECKPOINT.shards[1])
        if not marker.exists():
            with marker.open("x") as stream:
                stream.write(receipt)
                stream.flush()
                os.fsync(stream.fileno())
        parent_fd = os.open(models, os.O_RDONLY | os.O_DIRECTORY)
        try:
            no_replace(parent_fd, staging.name, parent_fd, destination.name)
        finally:
            os.close(parent_fd)
        print(f"Verified Qwen 4 variant installed at {destination}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--staged-dir", type=Path, help="Reuse a private staged download")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--standalone",
        action="store_true",
        help="Allow fetching both pinned shards from Hugging Face (32.04 GB total).",
    )
    mode.add_argument(
        "--offline",
        action="store_true",
        help="Verify or install from complete local files only. Never download.",
    )
    parser.epilog = (
        "By default the installer may fetch shard 1 (20.52 GB) and needs shard 2 locally. "
        "No model is started or selected."
    )
    args = parser.parse_args(argv)
    previous = os.umask(0o077)
    try:
        install(args)
    except BlockingIOError:
        parser.exit(1, "Another Qwen installer is running. Retry when it finishes.\n")
    except subprocess.CalledProcessError as exc:
        parser.exit(
            1,
            f"Download failed (curl exit {exc.returncode}). Check your network and disk space, "
            "then rerun the same command to resume.\n",
        )
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Qwen installation stopped: {exc}\n")
    finally:
        os.umask(previous)


if __name__ == "__main__":
    main()
