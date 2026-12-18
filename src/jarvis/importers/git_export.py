"""Read bare Git snapshots in a sandbox, without trusting exported configuration."""

from __future__ import annotations

import hashlib
import os
import re
import selectors
import signal
import subprocess
import time
from pathlib import Path

from ..inbox_images import IMAGE_SAMPLE, image_name, image_suffix
from ..sandbox import CommandSandbox
from .formats import CODE_EXTENSIONS, Record

ESSENTIAL = re.compile(
    r"(?:HEAD|packed-refs|refs/(?:heads|tags)/.+|objects/[0-9a-f]{2}/[0-9a-f]{38,62}|objects/pack/pack-[0-9a-f]{40,64}\.(?:pack|idx))\Z"
)
OID = re.compile(rb"[0-9a-f]{40,64}\Z")


def git_read(repo, arguments, limit):
    args = (
        CommandSandbox.base()
        + ["--ro-bind", str(repo), "/repo", "--remount-ro", "/", "--"]
        + CommandSandbox.limits()
        + [
            "/usr/bin/git",
            "--no-optional-locks",
            "--no-replace-objects",
            "-c",
            "safe.directory=/repo",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "--git-dir=/repo",
            *arguments,
        ]
    )
    process = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        env={"PATH": "/usr/bin:/bin"},
    )
    output, errors = bytearray(), bytearray()
    deadline = time.monotonic() + 25
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ, output)
            selector.register(process.stderr, selectors.EVENT_READ, errors)
            while selector.get_map():
                if time.monotonic() >= deadline:
                    raise ValueError("Git snapshot read timed out")
                for key, _ in selector.select(0.1):
                    data = os.read(key.fileobj.fileno(), 65536)
                    if not data:
                        selector.unregister(key.fileobj)
                        continue
                    key.data.extend(data)
                    if len(output) > limit or len(errors) > 8192:
                        raise ValueError("Git snapshot output exceeds limit")
        if process.wait(timeout=2):
            raise ValueError("Git snapshot unavailable: " + errors.decode(errors="replace")[:500])
        return bytes(output)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        process.stdout.close()
        process.stderr.close()


class GitStager:
    def __init__(self, root: Path, *, skip_images=False):
        self.skip_images = skip_images
        self.ignored_images = 0
        self.root = root
        self.repos = {}

    def sink(self, member):
        parts = member.split("/")
        index = next((i for i, p in enumerate(parts) if p.endswith(".git")), None)
        if index is None:
            return None
        relative = "/".join(parts[index + 1 :])
        if not ESSENTIAL.fullmatch(relative):
            return None
        name = "/".join(parts[: index + 1])
        repo = self.repos.setdefault(name, self.root / hashlib.sha256(name.encode()).hexdigest())
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        # Every name has already passed archive traversal/link checks.
        return target.open("xb")

    def records(self, warnings):
        for member, repo in self.repos.items():
            (repo / "refs").mkdir(exist_ok=True)
            (repo / "objects").mkdir(exist_ok=True)
            title = member.removeprefix("repositories/").removesuffix(".git")
            try:
                tree = git_read(
                    repo, ["ls-tree", "-r", "-l", "-z", "--full-tree", "HEAD"], 4 * 1024**2
                )
                entries = tree.split(b"\0")
                if len(entries) > 10001:
                    raise ValueError("Repository snapshot exceeds 10,000 files")
                for entry in entries:
                    if not entry:
                        continue
                    info, raw_path = entry.split(b"\t", 1)
                    mode, kind, oid, size = info.split()
                    path = raw_path.decode("utf-8", errors="replace")
                    if (
                        mode not in {b"100644", b"100755"}
                        or kind != b"blob"
                        or not OID.fullmatch(oid)
                    ):
                        warnings.append(
                            {"member": member, "warning": f"Skipped non-regular Git entry: {path}"}
                        )
                        continue
                    if self.skip_images and image_name(path):
                        self.ignored_images += 1
                        continue
                    length = int(size)
                    metadata = {
                        "repository": title,
                        "path": path,
                        "blob": oid.decode(),
                        "bytes": length,
                    }
                    locator = f"HEAD:{path}@{oid.decode()}"
                    content = f"Repository attachment: {title}/{path}\nBytes: {length}\nGit blob: {oid.decode()}\nRetained in original Git archive."
                    category = "attachment"
                    if length <= 2 * 1024**2:
                        raw = git_read(repo, ["cat-file", "blob", oid.decode()], length)
                        if self.skip_images and image_suffix(raw[:IMAGE_SAMPLE]):
                            self.ignored_images += 1
                            continue
                        try:
                            decoded = raw.decode("utf-8-sig")
                            if "\x00" not in decoded:
                                content = decoded
                                category = (
                                    "code" if Path(path).suffix in CODE_EXTENSIONS else "document"
                                )
                        except UnicodeError:
                            pass
                    yield (
                        Record(
                            "github",
                            category,
                            title + "/" + path + "@" + oid.decode(),
                            title,
                            title + "/" + path,
                            "unknown",
                            "repository_file",
                            None,
                            content,
                            locator,
                            metadata,
                        ),
                        member,
                    )
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                warnings.append({"member": member, "warning": str(exc)[:700]})
