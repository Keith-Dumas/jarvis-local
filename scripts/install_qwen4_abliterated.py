"""Install JARVIS's optional Qwen 4 weights using its existing stock model."""

import argparse
import fcntl
import hashlib
import json
import os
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


def download(path):
    size = CHECKPOINT.shards[0][0]
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > size:
            raise ValueError(f"Unexpected staged download: {path}")
        if info.st_size == size:
            return
    url = (
        f"https://huggingface.co/{CHECKPOINT.source}/resolve/"
        f"{CHECKPOINT.revision}/{QUANT}/{shard_name(1)}"
    )
    subprocess.run(
        [
            "curl",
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staged-dir", type=Path, help="Reuse a private staged download")
    args = parser.parse_args()
    os.umask(0o077)
    home = Path(os.environ.get("JARVIS_QWEN4_HOME", "~/.local/share/jarvis-qwen4")).expanduser()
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
            if not destination.is_symlink() and assets(ABLITERATED_MODEL) is not None:
                print(f"Verified Qwen 4 variant is already installed at {destination}")
                return
            raise FileExistsError(f"Existing model directory preserved: {destination}")
        staging.mkdir(mode=0o700, exist_ok=True)
        info = staging.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("The staging directory must be private and owned by the current user")
        if not stock.is_file() or stock.is_symlink():
            raise FileNotFoundError("Install the stock JARVIS Qwen 4 UD-IQ4_XS model first")
        first = staging / shard_name(1)
        print(f"Preparing the pinned Qwen 4 shard in {staging}", flush=True)
        download(first)
        print("Verifying both GGUF shards by SHA-256", flush=True)
        verify(first, CHECKPOINT.shards[0])
        reuse_stock_shard(stock, staging / shard_name(2))
        marker = staging / "provenance.json"
        receipt = json.dumps(provenance(), indent=2) + "\n"
        if marker.exists() or marker.is_symlink():
            if (
                not stat.S_ISREG(marker.lstat().st_mode)
                or marker.stat().st_size != len(receipt)
                or marker.read_text() != receipt
            ):
                raise FileExistsError(f"Existing provenance file preserved: {marker}")
        else:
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


if __name__ == "__main__":
    main()
