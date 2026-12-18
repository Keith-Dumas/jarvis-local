"""Fetch one pinned coding GGUF with resumable, bounded ranges and verify before publishing."""

import concurrent.futures
import fcntl
import hashlib
import json
import os
import shutil
import stat
import threading
import time
import urllib.request
from pathlib import Path

REPO = "bartowski/huihui-ai_Qwen3-Coder-Next-abliterated-GGUF"
REVISION = "4b24fbac95c8496ceb09c3e95d15f9f9d11427d4"
NAME = "huihui-ai_Qwen3-Coder-Next-abliterated-Q4_K_M.gguf"
SIZE = 48556632000
SHA = "8e2dc7bbc8d65b0a2ea8c86586bf71e457c2171f59d726117e13b19dbede305d"
ROOT = (
    Path(os.environ.get("JARVIS_QWEN4_HOME", "~/.local/share/jarvis-qwen4")).expanduser()
    / "models"
    / "Coder-Next-Q4_K_M"
)
BLOCK = 256 * 2**20
URL = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{NAME}"


class HTTPS(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise ValueError("An HTTPS redirect is required")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def private(path):
    handle = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(handle)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
        or info.st_mode & 0o077
    ):
        os.close(handle)
        raise ValueError("Expected private staging file")
    return os.fdopen(handle, "r+b", buffering=0)


def download(out, marks):
    done = set()
    for line in marks:
        if line.strip().isdigit():
            idx = int(line)
            if (
                0 <= idx * BLOCK < SIZE
                and min((idx + 1) * BLOCK, SIZE) <= os.fstat(out.fileno()).st_size
            ):
                done.add(idx)
    needed = SIZE - sum(min(BLOCK, SIZE - i * BLOCK) for i in done)
    if shutil.disk_usage(ROOT).free < needed + 2**30:
        raise ValueError("Insufficient free space")
    mutex = threading.Lock()

    def fetch(index):
        start = index * BLOCK
        end = min(SIZE, start + BLOCK)
        opener = urllib.request.build_opener(HTTPS())
        cursor = start
        for attempt in range(10):
            try:
                req = urllib.request.Request(
                    f"{URL}?download=true&start={cursor}",
                    headers={
                        "Range": f"bytes={cursor}-{end - 1}",
                        "Accept-Encoding": "identity",
                        "User-Agent": "JARVIS-local-weight-installer/1",
                    },
                )
                with opener.open(req, timeout=75) as stream:
                    if (
                        stream.status != 206
                        or stream.headers.get("Content-Range") != f"bytes {cursor}-{end - 1}/{SIZE}"
                    ):
                        raise ValueError("Range verification failed")
                    while cursor < end:
                        data = stream.read(min(2**20, end - cursor))
                        if not data:
                            raise OSError("Incomplete response")
                        if os.pwrite(out.fileno(), data, cursor) != len(data):
                            raise OSError("Incomplete write")
                        cursor += len(data)
                break
            except (OSError, ValueError) as exc:
                print(
                    "Retry",
                    index,
                    attempt,
                    type(exc).__name__,
                    getattr(exc, "code", None),
                    flush=True,
                )
                if attempt == 9:
                    raise RuntimeError("Retry the installer to resume") from None
                time.sleep(min(3 * 2**attempt, 75))
        with mutex:
            os.fdatasync(out.fileno())
            marks.write(f"{index}\n".encode())
            os.fsync(marks.fileno())
            done.add(index)
            print(f"{len(done)} of {(SIZE + BLOCK - 1) // BLOCK} ranges verified", flush=True)

    remaining = [i for i in range((SIZE + BLOCK - 1) // BLOCK) if i not in done]
    if remaining:
        with concurrent.futures.ThreadPoolExecutor(8) as executor:
            list(executor.map(fetch, remaining))


def main():
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = ROOT.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("The coding model needs a private directory")
    with private(ROOT / ".lock") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        target = ROOT / NAME
        partial = ROOT / (NAME + ".partial")
        receipt = ROOT / "provenance.json"
        if not target.exists():
            with private(partial) as out, private(ROOT / ".ranges") as marks:
                download(out, marks)
        source = target if target.exists() else partial
        if not stat.S_ISREG(source.lstat().st_mode) or source.stat().st_size != SIZE:
            raise ValueError("Unexpected GGUF size or file type")
        print("Checking full SHA-256", flush=True)
        with source.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        if digest != SHA:
            raise ValueError("Checksum mismatch. Keep the staged file isolated.")
        if source == partial:
            os.link(source, target)
            source.unlink()
        record = dict(
            source=REPO,
            revision=REVISION,
            name=NAME,
            size=SIZE,
            sha256=SHA,
            mtime_ns=target.stat().st_mtime_ns,
        )
        if receipt.exists():
            if json.loads(receipt.read_text()) != record:
                raise ValueError("An unrelated receipt exists")
        else:
            with receipt.open("x") as f:
                json.dump(record, f)
                f.flush()
                os.fsync(f.fileno())
        print("Verified coding model installed", flush=True)


if __name__ == "__main__":
    main()
