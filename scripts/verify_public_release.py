"""Offline privacy and integrity gate for a staged source tree or a full Git clone.

Run with python3 -I from a trusted copy. Supply an independently reviewed SHA-256
manifest (two spaces before each relative filename) and optionally a mode 0600
deny file of literal, case-insensitive phrases, one per line. Keep both external.
The checker never writes files, reads remotes, invokes hooks or prints input text.

Git checks cover the index and HEAD files plus identities and commit messages
across local refs. Old file contents and remote copies need separate review.
Source screening is heuristic. Review artwork and video manually before opting
in to media. The digest proves a match to the supplied files, not their safety.
"""

import argparse
import hashlib
import os
import re
import stat
import subprocess
import sys
import unicodedata
from pathlib import Path

MIB = 1024 * 1024
TEXT = {".css", ".html", ".js", ".md", ".py", ".service", ".sh", ".sql", ".svg", ".toml"}
SPECIAL = {
    ".gitignore",
    "LICENSE",
    "NOTICE",
    "deploy/desktop/control",
    "deploy/desktop/wheels.sha256",
    "deploy/desktop/jarvis-local.desktop",
    "deploy/desktop/jarvis-setup.desktop",
}
MEDIA = {".png": b"\x89PNG\r\n\x1a\n", ".webm": b"\x1aE\xdf\xa3"}
MASKED = re.compile(r"(?:[\w+-]+@users\.noreply\.github\.com|noreply@github\.com)")
EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]{1,128}@([\w.-]{1,180}\.[a-z]{2,24})\b")
HOME = re.compile(r"(?:[/\\](?:home|users)[/\\]+)(?!fixture[/\\])[\w.@-]+")
SECRET = re.compile(
    r"-----begin [a-z0-9 ]{0,50}private key-----"
    r"|(?:gh[pousr]_|github_pat_|sk-(?:proj-)?)[a-z0-9_-]{16,}|(?:hf_|akia)[a-z0-9]{16,}"
    r"|(?:https?|ssh)://[^\s/@:]{1,128}:[^\s/@]{1,256}@"
    r"|(?:bearer\s+|[?#&]token=)[a-z0-9_.~-]{24,}"
)
ASSIGNMENT = re.compile(
    r"""\b(?:api[_-]?key|access[_-]?token|password|secret|token)['"]?\s*[:=]\s*['"][a-z0-9_+./~=-]{12,}['"]"""
)


class Blocked(Exception):
    """Only include fixed categories, counts and line numbers here."""


def require(ok, category, at=""):
    if not ok:
        raise Blocked(f"{category} {at}".strip())


def normal(value):
    return unicodedata.normalize("NFKC", value).casefold()


def screen(text, deny, at, *, fixture=False):
    text = normal(text)
    require(not any(term in text for term in deny), "deny-list match", at)
    require(not HOME.search(text), "local profile path", at)
    require(not SECRET.search(text), "possible credential", at)
    for match in ASSIGNMENT.finditer(text):
        # Only excuse obvious placeholders inside synthetic test harnesses.
        require(
            fixture and re.search(r"synthetic|fixture-|dummy-|[-]example|browser-token", match[0]),
            "possible credential",
            at,
        )
    for match in EMAIL.finditer(text):
        domain = match[1]
        require(
            MASKED.fullmatch(match[0])
            or domain in {"example.com", "example.org", "example.net"}
            or domain.endswith((".test", ".invalid", ".example")),
            "possible personal email",
            at,
        )


def safe_mode(info, at):
    require(not info.st_mode & 0o7022, "unsafe permissions", at)


def read_file(path, limit, at, *, parent=None, private=False):
    before = os.stat(path, dir_fd=parent, follow_symlinks=False)
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "link or special file", at)
    safe_mode(before, at)
    if private:
        require(
            before.st_uid == os.getuid() and not before.st_mode & 0o077,
            "deny file must be owner-only",
        )
    require(before.st_size <= limit, "size limit exceeded", at)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags, dir_fd=parent), "rb") as stream:
        opened = os.fstat(stream.fileno())
        require(os.path.samestat(before, opened), "file replaced", at)
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    require(
        before.st_ctime_ns == after.st_ctime_ns and len(data) == before.st_size,
        "file changed",
        at,
    )
    return data, before.st_mode


def external(path, root, *, private=False):
    require(not path.resolve().is_relative_to(root), "control files must stay outside tree")
    data, _ = read_file(path, 65536 if private else 2 * MIB, "in control file", private=private)
    return data.decode("utf-8").splitlines()


def manifest(lines, deny, media):
    require(0 < len(lines) <= 10000, "invalid manifest size")
    expected = {}
    unique = set()
    for index, line in enumerate(lines, 1):
        at = f"at manifest line {index}"
        match = re.fullmatch(r"([0-9a-fA-F]{64})  (.+)", line)
        require(match, "malformed digest", at)
        name = match[2]
        parts = name.split("/")
        require(
            name.isprintable()
            and not set("\\:").intersection(name)
            and all(part and part == part.strip() and not part.endswith(".") for part in parts)
            and (name in SPECIAL or all(not part.startswith(".") for part in parts)),
            "unsafe path",
            at,
        )
        key = normal(name)
        require(key not in unique, "duplicate path", at)
        unique.add(key)
        screen(name, deny, at)
        ext = Path(name).suffix
        require(
            name in SPECIAL or ext in TEXT or (media and ext in MEDIA),
            "unsupported file type",
            at,
        )
        expected[name] = (match[1].lower(), at)
    return expected


def check_contents(name, data, mode, deny, at):
    ext = Path(name).suffix
    if mode & 0o111:
        require(ext in {".py", ".sh"} and data.startswith(b"#!"), "unexpected executable", at)
    if ext in MEDIA:
        require(data.startswith(MEDIA[ext]), "unexpected media header", at)
        if deny:
            lower = data.lower()
            require(not any(term.encode() in lower for term in deny), "deny-list match", at)
        return
    text = data.decode("utf-8")
    require(not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text), "binary data", at)
    screen(text, deny, at, fixture=name.startswith(("tests/", "scripts/verify_")))


def git_checks(root, blobs, deny):
    gitdir = root / ".git"

    def git(*args):
        result = subprocess.run(
            [
                "git",
                "--no-replace-objects",
                "--git-dir",
                str(gitdir),
                "-c",
                "core.fsmonitor=false",
                *args,
            ],
            env={
                "PATH": os.defpath,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_ALLOW_PROTOCOL": "",
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_OPTIONAL_LOCKS": "0",
                "GIT_PAGER": "cat",
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        require(result.returncode == 0, "Git inspection failed")
        return result.stdout.decode("utf-8")

    for path in ("shallow", "info/grafts", "objects/info/alternates"):
        require(not (gitdir / path).exists(), "full independent Git clone required")
    algorithm = git("rev-parse", "--show-object-format").strip()
    require(algorithm in {"sha1", "sha256"}, "unknown Git object format")
    tree = {}
    index = {}
    for name, (mode, sha1, sha256) in blobs.items():
        oid = sha1 if algorithm == "sha1" else sha256
        perm = "100755" if mode & 0o100 else "100644"
        tree[name] = f"{perm} blob {oid}\t{name}"
        index[name] = f"{perm} {oid} 0\t{name}"
    require(
        sorted(git("ls-tree", "-rz", "HEAD").split("\0")[:-1]) == sorted(tree.values())
        and sorted(git("ls-files", "--stage", "-z").split("\0")[:-1]) == sorted(index.values()),
        "checkout or index differs from HEAD",
    )
    raw = git(
        "log",
        "--all",
        "HEAD",
        "--no-show-signature",
        "-z",
        "--format=%an%x00%ae%x00%cn%x00%ce%x00%B",
    )
    fields = raw.split("\0")
    require(len(fields) > 1 and fields.pop() == "" and len(fields) % 5 == 0, "invalid Git log")
    for i in range(0, len(fields), 5):
        author, email, committer, contact, message = fields[i : i + 5]
        at = f"at Git commit {i // 5 + 1}"
        require(author.strip() and committer.strip(), "missing Git name", at)
        require(MASKED.fullmatch(email) and MASKED.fullmatch(contact), "unmasked Git email", at)
        for item in (author, email, committer, contact, message):
            screen(item, deny, at)
    return len(fields) // 5


def walk_error(error):
    raise error


def verify(args):
    require(not args.tree.is_symlink() and args.tree.is_dir(), "directory required")
    root = args.tree.resolve(strict=True)
    deny = set()
    if args.deny_file:
        deny = {
            normal(line.strip())
            for line in external(args.deny_file, root, private=True)
            if line.strip()
        }
        require(0 < len(deny) <= 256, "expected 1 to 256 deny phrases")
    expected = manifest(external(args.manifest, root), deny, args.reviewed_media)
    directories = {str(p) for name in expected for p in Path(name).parents}
    total = 0
    blobs = {}
    has_git = False
    for current, dirs, files, fd in os.fwalk(root, onerror=walk_error, follow_symlinks=False):
        relative = Path(current).relative_to(root)
        safe_mode(os.fstat(fd), "on directory")
        for directory in dirs.copy():
            info = os.stat(directory, dir_fd=fd, follow_symlinks=False)
            require(stat.S_ISDIR(info.st_mode), "linked directory")
            safe_mode(info, "on directory")
            if relative == Path(".") and directory == ".git":
                dirs.remove(directory)
                has_git = True
            else:
                require(str(relative / directory) in directories, "unexpected directory")
        for filename in files:
            name = str(relative / filename)
            require(name in expected, "unexpected file")
            digest, at = expected.pop(name)
            limit = 32 * MIB if Path(name).suffix in MEDIA else 2 * MIB
            data, mode = read_file(filename, limit, at, parent=fd)
            total += len(data)
            require(total <= 128 * MIB, "tree size limit exceeded")
            require(hashlib.sha256(data).hexdigest() == digest, "SHA-256 mismatch", at)
            check_contents(name, data, mode, deny, at)
            blob = f"blob {len(data)}\0".encode() + data
            blobs[name] = (
                mode,
                hashlib.sha1(blob, usedforsecurity=False).hexdigest(),
                hashlib.sha256(blob).hexdigest(),
            )
    require(not expected, "manifest entries missing")
    commits = git_checks(root, blobs, deny) if has_git else 0
    return len(blobs), commits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tree", type=Path)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--deny-file", type=Path, help="private literal phrases, one per line")
    parser.add_argument(
        "--reviewed-media",
        action="store_true",
        help="allow manually reviewed PNG and WebM files pinned by the manifest",
    )
    args = parser.parse_args()
    try:
        count, commits = verify(args)
    except Blocked as error:
        print(f"BLOCKED — {error}", file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        print("BLOCKED — unreadable input, invalid UTF-8 or Git error", file=sys.stderr)
        return 1
    noun = "commit" if commits == 1 else "commits"
    git = f"{commits} Git {noun} checked" if commits else "no Git metadata"
    print(f"PASS — {count} files match the supplied manifest, {git}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
