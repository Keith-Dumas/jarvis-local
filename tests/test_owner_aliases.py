"""Confirmed aliases identify message authors without merging source identities."""

import json
import threading
from dataclasses import replace
from threading import Event
from unittest.mock import patch

import test_continuity
import test_release

from jarvis.background import BackgroundJobs
from jarvis.identity import OwnerIdentityService
from jarvis.import_service import ImportService
from jarvis.knowledge import conversation_attribution
from jarvis.profile import ProfileService
from jarvis.web import LocalServer, WebApp


class OwnerAliasTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.identity = OwnerIdentityService(self.db)
        self.imports = ImportService(self.settings, self.db)

    def save(self, aliases=None):
        return self.identity.replace_aliases(
            ["Robin", "summercloud", "Avery"] if aliases is None else aliases,
            self.identity.snapshot()["review_token"],
        )

    def messages(self, authors, platform="instagram", thread="one", content=None):
        path = self.root / f"{platform}-{thread}.json"
        path.write_text(
            json.dumps(
                {
                    "thread_path": thread,
                    "messages": [
                        {
                            "sender_name": name,
                            "timestamp_ms": 1700000000000 + index * 1000,
                            "content": content or f"AliasFixture statement {index}.",
                        }
                        for index, name in enumerate(authors)
                    ],
                }
            )
        )
        self.imports.import_path(path)
        with self.db.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM import_records WHERE platform=? AND thread_id=? "
                    "ORDER BY occurred_at,id",
                    (platform, thread),
                )
            ]

    def self_names(self, rows):
        return {
            row["author"]: self.imports.store.record(row["id"])["author_is_self"] for row in rows
        }

    def evidence(self):
        with self.db.connect() as connection:
            return {
                table: [
                    tuple(row)
                    for row in connection.execute("SELECT * FROM " + table + " ORDER BY 1,2")
                ]
                for table in ("import_records", "record_origins", "documents", "chunks", "memories")
            }

    def test_aliases_are_empty_until_confirmed_and_persist_without_schema_change(self):
        self.assertEqual(self.identity.snapshot()["aliases"], [])
        saved = self.save()
        self.assertEqual(saved["aliases"], ["Robin", "summercloud", "Avery"])
        self.assertEqual(OwnerIdentityService(self.db).snapshot(), saved)
        self.assertEqual(ProfileService(self.db).snapshot()["owner_aliases"], saved)
        with self.db.connect() as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 7)
            detail = json.loads(
                connection.execute(
                    "SELECT detail FROM profile_events WHERE action='owner_aliases'"
                ).fetchone()[0]
            )
        self.assertEqual(detail, {"before": [], "after": saved["aliases"]})

    def test_existing_evidence_is_attributed_without_rewrites_or_memory_creation(self):
        rows = self.messages(["Robin", "summercloud", "Avery", "Other"])
        before = self.evidence()
        self.save()
        self.assertEqual(
            self.self_names(rows),
            {"Robin": True, "summercloud": True, "Avery": True, "Other": False},
        )
        self.assertEqual(self.evidence(), before)
        self.assertEqual(self.imports.store.proposals(), [])
        self.assertEqual(
            {
                item["author"]: item["is_self"]
                for item in conversation_attribution(self.db, "instagram", "one")[
                    "observed_senders"
                ]
            },
            self.self_names(rows),
        )
        results = self.retriever.search("AliasFixture", semantic=False)
        self.assertEqual(
            {item["author"]: item["author_is_self"] for item in results}, self.self_names(rows)
        )

    def test_future_imports_only_propose_facts_from_confirmed_aliases(self):
        self.save()
        rows = self.messages(
            ["Robin", "summercloud", "Avery", "Other"], content="I live in Halifax."
        )
        proposals = self.imports.store.proposals()
        self.assertEqual(len(proposals), 3)
        self.assertEqual({item["author"] for item in proposals}, {"Robin", "summercloud", "Avery"})
        self.assertTrue(all(item["status"] == "pending" for item in proposals))
        self.assertEqual(self.db.list_memories(), [])
        self.assertTrue(
            all(self.self_names(rows)[name] for name in ("Robin", "summercloud", "Avery"))
        )

    def test_case_outer_whitespace_and_global_platform_scope_are_exact(self):
        self.save([" Robin ", "summercloud", "Avery"])
        names = [
            "ROBIN",
            " robin\t",
            "AvErY",
            "summercloud",
            "robiny",
            "xRobin",
            "@Robin",
            "Robin Wren",
        ]
        expected = dict.fromkeys(names, False)
        for name in names[:4]:
            expected[name] = True
        for platform in ("instagram", "meta"):
            self.assertEqual(
                self.self_names(self.messages(names, platform, thread=platform)), expected
            )

    def test_full_unicode_name_and_at_sign_require_literal_confirmation(self):
        self.save(["Summercloudlights🌟", "@Avery"])
        rows = self.messages(
            ["SUMMERCLOUDLIGHTS🌟", "summercloud", "Summercloudlights", "@avery", "Avery"]
        )
        self.assertEqual(
            self.self_names(rows),
            {
                "SUMMERCLOUDLIGHTS🌟": True,
                "summercloud": False,
                "Summercloudlights": False,
                "@avery": True,
                "Avery": False,
            },
        )

    def test_assistant_system_tool_roles_never_count_as_owner(self):
        self.save()
        rows = self.messages(["Robin"] * 6)
        roles = ["assistant", "system", "tool", "ASSISTANT", "\ttool\r", "user"]
        with self.db.connect() as connection:
            for row, role in zip(rows, roles, strict=True):
                connection.execute("UPDATE import_records SET role=? WHERE id=?", (role, row["id"]))
        self.imports.store.identify("instagram", "Robin")
        for row, role in zip(rows, roles, strict=True):
            self.assertIs(self.imports.store.record(row["id"])["author_is_self"], role == "user")
        self.assertEqual(self.imports.store.authors()[0]["records"], len(rows))
        self.assertTrue(self.imports.store.authors()[0]["is_self"])
        with self.db.connect() as connection:
            connection.execute("UPDATE import_records SET role='tool' WHERE role='user'")
        self.assertFalse(self.imports.store.authors()[0]["is_self"])

    def test_unlink_persists_per_platform_override_and_relink_clears_it(self):
        self.save()
        rows = self.messages(["Robin", "ROBIN"])
        other = self.messages(["Robin"], platform="meta")
        ProfileService(self.db).unlink("instagram", "Robin")
        self.assertEqual(self.self_names(rows), {"Robin": False, "ROBIN": False})
        self.assertEqual(self.self_names(other), {"Robin": True})
        self.save(["Robin", "Avery"])
        self.assertEqual(self.self_names(rows), {"Robin": False, "ROBIN": False})
        future = self.messages(["Robin"], thread="future", content="I live in Halifax.")
        self.assertEqual(self.self_names(future), {"Robin": False})
        self.assertEqual(self.imports.store.proposals(), [])
        self.imports.store.identify("instagram", "Robin")
        self.assertEqual(self.self_names(rows), {"Robin": True, "ROBIN": True})
        self.assertEqual(self.identity.snapshot()["excluded_accounts"], [])

    def test_removed_alias_stops_recognition_without_removing_explicit_links(self):
        self.save()
        rows = self.messages(["Robin", "Avery"])
        self.imports.store.identify("instagram", "Robin")
        self.save([])
        self.assertEqual(self.self_names(rows), {"Robin": True, "Avery": False})

    def test_github_profile_alias_still_requires_account_confirmation(self):
        self.save()
        path = self.root / "users.json"
        path.write_text(
            json.dumps(
                [
                    {
                        "type": "user",
                        "url": "https://github.com/Robin",
                        "login": "Robin",
                        "name": "Robin",
                    }
                ]
            )
        )
        self.imports.import_path(path)
        self.assertEqual(self.imports.store.proposals(), [])
        self.imports.store.identify("github", "Robin")
        self.assertEqual(
            {item["key"] for item in self.imports.store.proposals()},
            {"accounts.github", "profile.name"},
        )
        self.assertEqual(self.db.list_memories(), [])

    def test_unlink_during_model_discovery_prevents_publication(self):
        self.save()
        self.messages(["Robin"], content="I prefer Neovim for editing code.")
        jobs = BackgroundJobs(self.agent)
        ident = jobs.enqueue("memory", {"filters": {"platform": "instagram"}}, {"limit": 1})
        job = next(row for row in jobs.list() if row["id"] == ident)

        def response(model, messages, **kwargs):
            evidence = json.loads(messages[-1]["content"])[0]
            ProfileService(self.db).unlink("instagram", "Robin")
            item = {
                **evidence,
                "key": "preferences.editor",
                "value": "Neovim",
                "quote": evidence["text"],
            }
            item.pop("text")
            yield {"message": {"content": json.dumps({"proposals": [item]})}, "done": True}

        with patch.object(self.provider, "chat_stream", side_effect=response):
            jobs.step(job)
        self.assertEqual(self.imports.store.proposals(), [])
        self.assertEqual(self.db.list_memories(), [])
        self.assertEqual(jobs.discovery.rows(job, Event()), [])

    def test_stale_review_token_rejects_overwriting_aliases_or_unlink_override(self):
        token = self.identity.snapshot()["review_token"]
        self.save()
        with self.assertRaisesRegex(ValueError, "changed"):
            self.identity.replace_aliases(["Other"], token)
        token = self.identity.snapshot()["review_token"]
        ProfileService(self.db).unlink("instagram", "Robin")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.identity.replace_aliases([], token)
        self.assertEqual(self.identity.snapshot()["aliases"], ["Robin", "summercloud", "Avery"])

    def test_validation_rejects_ambiguous_reserved_or_unbounded_aliases(self):
        for aliases in (
            None,
            "Robin",
            [None],
            [""],
            ["\n"],
            ["Robin", "robin"],
            ["assistant"],
            ["unknown"],
            ["a\nb"],
            ["a" * 121],
            [str(i) for i in range(51)],
        ):
            with self.subTest(aliases=aliases), self.assertRaises(ValueError):
                self.save(aliases) if aliases is not None else self.identity.replace_aliases(
                    None, ""
                )
        self.assertEqual(self.identity.snapshot()["aliases"], [])

    def test_corrupt_settings_fail_closed_without_breaking_record_reads(self):
        rows = self.messages(["Robin"])
        for raw in (
            "invalid json",
            '{"aliases":"Robin"}',
            '{"aliases":[],"excluded_accounts":["invalid"]}',
        ):
            with self.db.connect() as connection:
                connection.execute(
                    "INSERT OR REPLACE INTO app_settings VALUES ('owner_identity',?)", (raw,)
                )
            self.assertEqual(self.identity.snapshot()["aliases"], [])
            self.assertEqual(self.self_names(rows), {"Robin": False})


class OwnerAliasWebTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.agent.settings = replace(self.settings, import_watch=False)
        self.app = WebApp(self.agent, "t" * 40)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        super().tearDown()

    request = test_continuity.ContinuityWebTests.request

    def test_authenticated_alias_contract_and_state_snapshot(self):
        status, config = self.request("owner-aliases")
        self.assertEqual(status, 200)
        body = {
            "aliases": ["Robin", "summercloud", "Avery"],
            "review_token": config["review_token"],
        }
        status, saved = self.request("owner-aliases", body)
        self.assertEqual(status, 200)
        self.assertEqual(saved["aliases"], body["aliases"])
        self.assertEqual(self.request("state")[1]["profile"]["owner_aliases"], saved)
        self.assertEqual(self.request("owner-aliases", body)[0], 400)
        self.assertEqual(self.db.list_memories(), [])

    def test_auth_origin_and_strict_request_validation(self):
        status, config = self.request("owner-aliases")
        self.assertEqual(status, 200)
        body = {"aliases": ["Robin"], "review_token": config["review_token"]}
        self.assertEqual(self.request("owner-aliases", auth=False)[0], 403)
        self.assertEqual(self.request("owner-aliases", body, auth=False)[0], 403)
        self.assertEqual(self.request("owner-aliases", body, origin="http://evil.test")[0], 403)
        self.assertEqual(self.request("owner-aliases", {"aliases": ["Robin"]})[0], 400)
        self.assertEqual(self.request("owner-aliases", {**body, "unexpected": True})[0], 400)
        self.assertEqual(self.request("owner-aliases")[1]["aliases"], [])
