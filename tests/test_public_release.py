"""Adversarial checks with temporary files and synthetic, offline Git identities."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "scripts" / "verify_public_release.py"
MASK = "123+release-bot@users.noreply.github.com"
CANARY = "private-canary-574a"
OTHER = CANARY + "@example.invalid"


class PublicReleaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.root = base / "stage"
        self.root.mkdir(mode=0o700)
        self.doc = self.root / "README.md"
        self.checks = base / "trusted.sha256"
        self.deny = base / "deny.txt"
        self.deny.write_text(CANARY)
        self.deny.chmod(0o600)
        self.write()

    def write(self, body=b"# Release\n", name="README.md"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(0o700)
        path.write_bytes(body)
        path.chmod(0o600)
        self.checks.write_text(f"{hashlib.sha256(body).hexdigest()}  {name}\n")
        self.checks.chmod(0o600)
        return path

    def verify(self, *args, good=False, contains=None):
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                str(CHECK),
                str(self.root),
                "--manifest",
                str(self.checks),
                *args,
            ],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=10,
        )
        self.assertNotIn(CANARY, result.stdout.casefold())
        self.assertNotIn(str(self.root), result.stdout)
        self.assertNotIn("Traceback", result.stdout)
        self.assertEqual(result.returncode, 0 if good else 1, result.stdout)
        self.assertTrue(result.stdout.startswith("PASS" if good else "BLOCKED"), result.stdout)
        if contains:
            self.assertIn(contains, result.stdout)

    def test_exact_set_and_digests(self):
        self.verify(good=True, contains="no Git metadata")
        self.doc.write_text(CANARY)
        self.verify(contains="mismatch")
        self.write()
        extra = self.root / CANARY
        extra.write_text(CANARY)
        self.verify(contains="unexpected file")
        extra.unlink()
        self.doc.unlink()
        self.verify(contains="missing")
        self.write(name="guide/Start here.md")
        self.verify(good=True)

    def test_manifest_format_collisions_and_external_controls(self):
        line = self.checks.read_text()
        for bad in ("", "bad", line + line, line + line.lower(), line.replace("  ", " ")):
            self.checks.write_text(bad)
            self.verify()
        for name in ("/absolute.md", "a/../b.md", "a//b.md", "a\\b.md", ".git/settings.md"):
            self.checks.write_text(line.replace("README.md", name))
            self.verify(contains="unsafe path")
        self.verify("--deny-file", self.doc, contains="outside tree")
        self.checks = self.doc
        self.verify(contains="outside tree")

    def test_private_terms_in_data_and_names_and_deny_permissions(self):
        self.write(CANARY.upper().encode())
        self.verify("--deny-file", self.deny, contains="deny-list")
        self.doc.unlink()
        self.write(name=CANARY + ".md")
        self.verify("--deny-file", self.deny, contains="deny-list")
        self.deny.chmod(0o644)
        self.verify("--deny-file", self.deny, contains="owner-only")

    def test_screening_and_fixture_examples(self):
        for text in (
            "/home/" + CANARY,
            "/home/" + CANARY + "/Downloads",
            "/Users/" + CANARY + "/Desktop",
            "C:\\Users\\" + CANARY + "\\Desktop",
            CANARY + "@mail." + "org",
            "ghp_" + "x" * 23,
            "hf_" + "x" * 24,
            "sk-proj-" + "x" * 24,
            "AKIA" + "9" * 16,
            "github_pat_" + "a" * 28,
            "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
            'API_KEY="' + CANARY + '"',
            "Bearer " + "x" * 24,
            "https://user:" + CANARY + "@example.invalid",
        ):
            self.write(text.encode())
            self.verify()
        self.doc.unlink()
        self.write(
            b'/home/fixture/tests\nemail@example.org\ntoken="synthetic-private"\nHF_HUB_DISABLE_TELEMETRY',
            name="tests/test_sample.py",
        )
        self.verify(good=True)
        self.write(('token="' + CANARY + '"').encode(), name="tests/test_sample.py")
        self.verify(contains="credential")

    def test_unsafe_permissions_and_links(self):
        self.doc.chmod(0o666)
        self.verify(contains="permissions")
        self.doc.chmod(0o755)
        self.verify(contains="executable")
        self.doc.chmod(0o600)
        external = self.root.parent / CANARY
        external.hardlink_to(self.doc)
        self.verify(contains="link")
        self.doc.unlink()
        self.doc.symlink_to(external)
        self.verify(contains="link")
        self.doc.unlink()
        os.mkfifo(self.doc)
        self.verify(contains="special")
        self.doc.unlink()
        self.write()
        (self.root / ".git").symlink_to(self.root.parent, target_is_directory=True)
        self.verify(contains="linked directory")

    def test_reviewed_media_requires_explicit_flag_and_header(self):
        self.doc.unlink()
        self.write(b"invalid", "diagram.png")
        self.verify(contains="file type")
        self.verify("--reviewed-media", contains="header")
        self.write(b"\x89PNG\r\n\x1a\n" + CANARY.encode(), "diagram.png")
        self.verify("--reviewed-media", "--deny-file", self.deny, contains="deny-list")
        self.verify("--reviewed-media", good=True)

    def test_disallowed_types_including_disguised_binary(self):
        for name in (".env", "private.sqlitedb", "input.zip", "model.gguf", "trace.log"):
            self.doc.unlink()
            self.doc = self.write(name=name)
            self.verify(contains="BLOCKED")
        self.doc.unlink()
        self.write(b"SQLite format 3\0", name="script.sql")
        self.verify(contains="binary data")
        self.write(b"\xff", name="script.sql")
        self.verify(contains="UTF-8")

    def git(self, *args, **overrides):
        if not shutil.which("git"):
            self.skipTest("Git required")
        env = dict(
            PATH=os.defpath,
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="Release Bot",
            GIT_COMMITTER_NAME="Release Bot",
            GIT_AUTHOR_EMAIL=MASK,
            GIT_COMMITTER_EMAIL=MASK,
        )
        subprocess.run(
            ["git", *args],
            check=True,
            cwd=self.root,
            env={**env, **overrides},
            umask=0o077,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )

    def commit(self, message="Initial", **identities):
        self.git("init", "-q")
        self.git("add", "README.md")
        self.git("commit", "--allow-empty", "-qm", message, **identities)

    def test_git_head_index_and_unexpected_untracked_files(self):
        self.commit()
        self.verify(good=True, contains="1 Git commit checked")
        self.write(b"changed\n")
        self.verify(contains="HEAD")
        self.git("add", "README.md")
        self.write()
        self.verify(contains="HEAD")
        self.git("add", "README.md")
        self.verify(good=True)
        (self.root / CANARY).write_text("untracked")
        self.verify(contains="unexpected file")

    def test_git_old_author_checked_even_when_latest_is_masked(self):
        self.commit(GIT_AUTHOR_EMAIL=OTHER)
        self.commit("Masked identity")
        self.verify(contains="unmasked Git email")

    def test_git_unmasked_committer(self):
        self.commit(GIT_COMMITTER_EMAIL=OTHER)
        self.verify(contains="unmasked Git email")

    def test_git_private_term_in_name(self):
        self.commit(GIT_COMMITTER_NAME=CANARY)
        self.verify("--deny-file", self.deny, contains="deny-list")

    def test_git_private_term_in_commit_message(self):
        self.commit(CANARY)
        self.verify("--deny-file", self.deny, contains="deny-list")
