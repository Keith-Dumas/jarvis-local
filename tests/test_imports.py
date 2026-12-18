from __future__ import annotations

import hashlib
import http.client
import json
import sqlite3
import subprocess
import tarfile
import zipfile
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import test_release

from jarvis.database import Database
from jarvis.import_service import ImportService, InboxWatcher
from jarvis.importers.archives import members
from jarvis.library_backup import backup_library, restore_library


def export_message(text="My name is Robin.", role="user", ident="u"):
    return {
        "mapping": {
            ident: {
                "parent": None,
                "message": {"id": ident, "author": {"role": role}, "content": {"parts": [text]}},
            }
        },
        "id": "chat-1",
        "title": "Profile",
        "current_node": ident,
    }


class ImportTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.service = ImportService(self.settings, self.db)

    def file(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data) if not isinstance(data, str) else data)
        return path

    def test_attribution_review_dedup_and_conflict(self):
        path = self.file(
            "conversations.json",
            [export_message(), export_message("My name is Wrong.", "assistant", "a")],
        )
        result = self.service.import_path(path)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["report"]["new_records"], 2)
        self.assertEqual(self.db.list_memories(), [])
        proposal = self.service.store.proposals()[0]
        self.assertEqual(proposal["value"], "Robin")
        self.assertEqual(len(self.service.store.proposals()), 1)
        self.db.upsert_memory("profile.name", "Old name", "test")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.service.store.review(proposal["id"], "approve", proposal["review_token"])
        proposal = self.service.store.proposals()[0]
        self.assertTrue(proposal["conflict"])
        self.service.store.review(proposal["id"], "approve", proposal["review_token"])
        self.assertEqual(self.db.list_memories()[0]["value"], "Robin")
        with self.assertRaises(ValueError):
            self.service.store.review(proposal["id"], "approve", proposal["review_token"])
        self.assertTrue(self.service.import_path(path)["duplicate"])
        result = self.service.retry(result["id"])
        self.assertEqual(result["report"]["new_records"], 0)
        self.assertEqual(len(self.service.store.proposals("approved")), 1)
        self.assertEqual(Path(result["blob_path"]).read_bytes(), path.read_bytes())
        self.assertEqual(
            len(
                self.service.store.record(self.service.store.records()["records"][0]["id"])[
                    "origins"
                ]
            ),
            1,
        )

    def test_overlapping_exports_revisions_and_branch(self):
        first = export_message()
        first["mapping"]["other"] = {
            "parent": None,
            "message": {
                "id": "other",
                "author": {"role": "user"},
                "content": {"parts": ["I live in Toronto."]},
            },
        }
        a = self.service.import_path(self.file("first.json", [first]))
        second = export_message()
        second["title"] = "Renamed"
        b = self.service.import_path(self.file("second.json", [second]))
        self.assertEqual(b["report"]["duplicates"], 1)
        self.assertEqual([p["key"] for p in self.service.store.proposals()], ["profile.name"])
        third = export_message("My name is K.")
        c = self.service.import_path(self.file("third.json", [third]))
        self.assertEqual(c["report"]["new_records"], 1)
        self.assertNotEqual(a["id"], c["id"])
        evidence = self.retriever.search("Robin")[0]
        self.assertEqual(evidence["platform"], "chatgpt")
        self.assertIn("normalized", evidence["line_basis"])
        self.assertEqual(evidence["role"], "user")

    def test_other_speakers_require_identity_and_rejection_sticks(self):
        data = {
            "title": "Chat",
            "participants": [{"name": "Robin"}, {"name": "Other"}],
            "thread_path": "one",
            "messages": [
                {"sender_name": "Robin", "timestamp_ms": 1000, "content": "I live in New York."},
                {"sender_name": "Other", "timestamp_ms": 2000, "content": "My name is Other."},
            ],
        }
        r = self.service.import_path(self.file("instagram_messages.json", data))
        self.assertEqual(self.service.store.proposals(), [])
        self.service.store.identify("instagram", "Robin")
        proposal = self.service.store.proposals()[0]
        self.assertEqual(proposal["value"], "New York")
        self.service.store.review(proposal["id"], "reject", proposal["review_token"])
        self.service.retry(r["id"])
        self.assertEqual(self.service.store.proposals(), [])
        self.assertEqual(self.db.list_memories(), [])

    def test_semantic_index_is_resumable_and_shared(self):
        self.service.import_path(self.file("notes.txt", "Cedar semantic evidence"))
        result = self.service.embed(self.provider)
        self.assertGreater(result["embedded_chunks"], 0)
        self.assertEqual(self.service.embed(self.provider)["embedded_chunks"], 0)
        self.assertEqual(self.db.embedded_chunks("test-embed")[0]["platform"], "documents")
        self.assertEqual(self.retriever.search("Cedar")[0]["match"], "hybrid")

    def test_actual_github_metadata_shape(self):
        data = [
            {
                "type": "user",
                "url": "https://github.com/example",
                "login": "example",
                "name": "Robin",
                "avatar_url": "x",
            },
            {
                "type": "repository",
                "url": "https://github.com/example/repo",
                "owner": "https://github.com/example",
                "name": "repo",
            },
        ]
        r = self.service.import_path(self.file("users.json", data))
        self.assertEqual(r["report"]["categories"], {"github/profile": 1, "github/repository": 1})
        self.assertEqual(self.service.store.proposals(), [])
        self.service.store.identify("github", "example")
        self.assertEqual(
            {p["key"] for p in self.service.store.proposals()}, {"accounts.github", "profile.name"}
        )

    def test_unsafe_archives_retain_original_but_index_nothing(self):
        for name in ["../escape", "/absolute", "safe/../../escape", "C:/escape", "a\\b"]:
            path = self.root / "unsafe.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("good.txt", "good")
                archive.writestr(name, "evil")
            result = self.service.import_path(path)
            self.assertEqual(result["status"], "error")
            self.assertTrue(Path(result["blob_path"]).exists())
        self.assertEqual(self.service.store.summary()["records"], 0)
        path = self.root / "link.tar.gz"
        with tarfile.open(path, "w:gz") as archive:
            info = tarfile.TarInfo("link")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            archive.addfile(info)
        self.assertEqual(self.service.import_path(path)["status"], "error")
        self.assertFalse((self.root / "escape").exists())

    def test_partial_parse_and_binary_inventory_and_limits(self):
        path = self.root / "mixed.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("bad.json", "{")
            archive.writestr("good.txt", "Cedar project")
            archive.writestr("photo.png", b"\x89PNG\0fake")
        r = self.service.import_path(path)
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["report"]["new_records"], 2)
        self.assertEqual(len(r["report"]["errors"]), 1)
        with patch("jarvis.importers.archives.MAX_ENTRIES", 1):
            with self.assertRaises(ValueError):
                list(members(path, path.name))
        huge = self.root / "huge.txt"
        huge.write_bytes(b"x" * (1024**2 + 1))
        service = ImportService(replace(self.settings, import_max_mb=1), self.db)
        with self.assertRaises(ValueError):
            service.import_path(huge)

    def test_watcher_stability_skip_partials_and_links(self):
        watcher = InboxWatcher(self.service)
        (self.settings.inbox / "note.txt.part").write_text("unfinished")
        (self.settings.inbox / "link.txt").symlink_to(self.file("outside.txt", "outside"))
        note = self.settings.inbox / "note.txt"
        note.write_text("original")
        watcher.poll()
        self.assertEqual(self.service.store.summary()["imports"], 0)
        watcher.poll()
        self.assertEqual(self.service.store.summary()["imports"], 1)
        watcher.poll()
        self.assertEqual(self.service.store.summary()["imports"], 1)
        note.write_text("revised")
        watcher.poll()
        watcher.poll()
        self.assertEqual(self.service.store.summary()["imports"], 2)

    def test_proposal_quote_must_match_and_does_not_write_memory(self):
        self.service.import_path(self.file("note.txt", "I use VS Code."))
        record = self.service.store.records()["records"][0]
        with self.assertRaises(ValueError):
            self.service.store.propose("editor", "Vim", record["id"], "Fabricated")
        self.service.store.propose("editor", "VS Code", record["id"], "I use VS Code.")
        self.assertEqual(self.db.list_memories(), [])

    def test_portable_library_backup_restore_and_corruption(self):
        r = self.service.import_path(self.file("note.md", "Portable evidence"))
        destination = self.root / "backup"
        backup_library(self.settings, destination)
        restored = restore_library(destination, self.root / "restored")
        db = Database(restored)
        with db.connect() as c:
            blob = c.execute("SELECT blob_path FROM imports").fetchone()[0]
        self.assertEqual(hashlib.sha256(Path(blob).read_bytes()).hexdigest(), r["id"])
        self.assertTrue(db.lexical_search("Portable"))
        with self.assertRaises(FileExistsError):
            backup_library(self.settings, destination)
        original = destination / "originals" / r["id"]
        original.chmod(0o600)
        original.write_text("corrupt")
        with self.assertRaisesRegex(ValueError, "checksum"):
            restore_library(destination, self.root / "badrestore")
        self.assertFalse((self.root / "badrestore").exists())

    def test_schema_one_upgrade_preserves_existing_rows(self):
        cid = self.agent.new_conversation("Existing")
        self.db.add_message(cid, "user", "Preserve me")
        # Representative v1: all v0.2 tables, none of the new v0.3 tables.
        with closing(sqlite3.connect(self.settings.database)) as c, c:
            c.execute("DROP VIEW effective_memory_proposals")
            c.execute("DROP TABLE memory_proposal_revisions")
            c.execute("DROP TRIGGER semantic_text_changed")
            c.execute("DROP VIEW project_members")
            c.execute("DROP VIEW project_members_direct")
            c.execute("DROP TABLE ocr_events")
            c.execute("DROP TABLE ocr_pages")
            for table in [
                "conversation_projects",
                "project_events",
                "project_items",
                "project_records",
                "project_links",
                "projects",
                "semantic_vectors",
                "background_jobs",
                "app_settings",
                "profile_events",
                "summaries",
                "memory_proposals",
                "record_origins",
                "import_events",
                "import_records",
                "import_identities",
                "imports",
            ]:
                c.execute("DROP TABLE " + table)
            c.execute("PRAGMA user_version=1")
        migrated = Database(self.settings.database)
        self.assertEqual(migrated.transcript(cid)["messages"][0]["content"], "Preserve me")
        with migrated.connect() as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 7)
        backups = list((self.root / "backups").glob("schema-1-*.sqlite3"))
        self.assertEqual(len(backups), 1)
        Database(self.settings.database)
        self.assertEqual(len(list((self.root / "backups").glob("schema-1-*.sqlite3"))), 1)

    def test_bare_git_pack_reads_files_ignores_config_hooks_and_symlinks(self):
        repo = self.root / "repo"
        repo.mkdir()

        def git(*args):
            return subprocess.run(
                ["/usr/bin/git", *args], cwd=repo, check=True, capture_output=True
            )

        git("init", "-b", "main")
        git("config", "user.email", "fixture@example.invalid")
        git("config", "user.name", "Fixture")
        (repo / "README.md").write_text("Cedar repository notes")
        (repo / "app.py").write_text('print("safe source")')
        (repo / "escape").symlink_to("/etc/passwd")
        git("add", ".")
        git("commit", "-m", "fixture")
        bare = self.root / "fixture.git"
        git("clone", "--bare", str(repo), str(bare))
        subprocess.run(
            ["/usr/bin/git", "--git-dir=" + str(bare), "repack", "-ad"],
            check=True,
            capture_output=True,
        )
        marker = self.root / "executed"
        (bare / "config").write_text(
            "[core]\n bare = true\n fsmonitor = touch " + str(marker) + "\n"
        )
        (bare / "hooks" / "post-checkout").write_text("#!/bin/sh\ntouch " + str(marker))
        path = self.root / "github.tar.gz"
        with tarfile.open(path, "w:gz") as archive:
            root = tarfile.TarInfo(".")
            root.type = tarfile.DIRTYPE
            archive.addfile(root)
            archive.add(bare, arcname="./repositories/fixture/repo.git")
        r = self.service.import_path(path)
        self.assertEqual(r["status"], "partial")  # explicit skipped symlink warning
        self.assertEqual(r["report"]["categories"], {"github/document": 1, "github/code": 1})
        self.assertFalse(marker.exists())
        self.assertTrue(self.db.lexical_search("Cedar"))
        self.assertFalse(self.db.lexical_search("root:x:0"))


class ImportWebTests(test_release.WebTests):
    def upload(self, name, raw, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        connection.request(
            "POST",
            "/api/import-upload?name=" + name,
            raw,
            {
                "Authorization": "Bearer " + self.app.token,
                "Content-Type": "application/octet-stream",
                **(headers or {}),
            },
        )
        response = connection.getresponse()
        result = (response.status, response.read())
        connection.close()
        return result

    def test_imports_report_saved_pause_without_changing_it(self):
        for value in (True, False):
            self.app.background.set_imports_paused(value)
            code, body, _ = self.request("/api/imports")
            self.assertEqual(code, 200)
            status = json.loads(body)
            self.assertEqual(status["watching"], self.settings.import_watch)
            self.assertEqual(status["paused"], value)
            self.assertEqual(self.app.background.imports_paused(), value)

    def test_upload_auth_scan_browse_download_and_review(self):
        raw = json.dumps([export_message()]).encode()
        self.assertEqual(self.upload("a.json", raw, {"Authorization": ""})[0], 403)
        self.assertEqual(self.upload("..%2Fescape.json", raw)[0], 400)
        self.assertEqual(self.upload("a.json", raw)[0], 202)
        self.app.imports.scan()
        status, body, _ = self.request("/api/imports")
        self.assertEqual(status, 200)
        batch = json.loads(body)["imports"][0]
        self.assertEqual(self.request("/api/import-original/" + batch["id"])[1], raw)
        records = json.loads(self.request("/api/import-records")[1])
        record_id = records["records"][0]["id"]
        self.assertIn("origins", json.loads(self.request("/api/import-record/" + record_id)[1]))
        proposal = json.loads(self.request("/api/import-proposals")[1])[0]
        review = {
            "id": proposal["id"],
            "decision": "approve",
            "review_token": proposal["review_token"],
        }
        self.assertEqual(self.request("/api/import-review", review)[0], 200)
        self.assertEqual(self.db.list_memories()[0]["value"], "Robin")
        self.assertEqual(self.request("/api/import-review", review)[0], 400)
        self.assertEqual(self.request("/imports.js")[0], 200)
