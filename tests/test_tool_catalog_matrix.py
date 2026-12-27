"""Round-trip the complete local tool catalog against a disposable workspace and library."""

import hashlib
import json
import os
import zipfile
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_protection
import test_release

from jarvis import compute_metrics, defense_evidence, defense_peers, defense_posture, protection
from jarvis.agent_requests import parse_proposal
from jarvis.import_service import ImportService
from jarvis.inbox_organizer import InboxOrganizer
from jarvis.projects import ProjectService
from jarvis.tools import ToolExecutor

SECURITY = {"security_host", "security_network", "security_devices", "security_alerts"}
CHANGES = {
    "read_page",
    "write_file",
    "remember",
    "run_command",
    "inbox_move",
    "inbox_undo",
    "inbox_ingest",
    "learning_prepare_qwen4",
}
PROJECT = {
    "read_page",
    "frame_prompt",
    "read_file",
    "list_files",
    "code_map",
    "workspace_checksum",
    "workspace_compare",
    "search_knowledge",
    "current_time",
    "write_file",
    "remember",
    "run_command",
}
PRIVATE_TEXT = "Fictional marigold field notes"
RESOURCES = dict(
    cpu="Fixture CPU",
    threads=4,
    cpu_pct=8,
    cpu_c=None,
    ram_total_mib=8192,
    ram_available_mib=4096,
    uptime_s=123,
    gpus=[
        dict(
            name="Fixture GPU",
            vram_total_mib=6144,
            vram_used_mib=1337,
            vram_free_mib=4807,
            compute_cap="8.9",
            gpu_pct=61,
            gpu_c=58,
            watts=38,
        )
    ],
)


class ToolCatalogMatrix(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "HOME": str(self.root),
                    "JARVIS_MODEL_LAB_HOME": str(self.root / "lab"),
                    "JARVIS_QWEN4_HOME": str(self.root / "qwen"),
                },
            )
        )
        self.metrics = self.enterContext(
            patch.object(compute_metrics, "snapshot", return_value=RESOURCES)
        )
        monitor = protection.Protection(SimpleNamespace(agent=self.agent, team=None))
        self.addCleanup(monitor.stop)
        self.enterContext(patch.object(monitor.link, "sample", return_value=test_protection.LINK))
        self.enterContext(
            patch.object(defense_posture, "collect", return_value=test_protection.HOST)
        )
        self.enterContext(
            patch.object(defense_peers, "snapshot", return_value=[test_protection.PC])
        )
        self.enterContext(
            patch.object(
                defense_evidence,
                "collect",
                return_value=[
                    test_protection.event(1, "failed"),
                    test_protection.event(2, "accepted"),
                ],
            )
        )
        self.security = Mock(wraps=monitor.tool_read)
        self.org = InboxOrganizer(ImportService(self.settings, self.db))
        self.cli = ToolExecutor(self.workspace, self.db, self.retriever, inbox=self.org)
        self.tools = self.bound("ask")
        self.readonly = self.bound("read-only")
        self.chat = self.db.create_conversation("Fixture")
        self.turn = self.db.start_turn(self.chat, {}, [])
        self.note = self.workspace / "note.txt"
        self.note.write_text(PRIVATE_TEXT)
        (self.workspace / "copy.txt").write_bytes(self.note.read_bytes())
        self.archive = self.settings.inbox / "fixture.zip"
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("notes.txt", PRIVATE_TEXT)
        archive = {
            "path": self.archive.name,
            "sha256": hashlib.sha256(self.archive.read_bytes()).hexdigest(),
        }
        self.args = {
            "read_page": {"url": "https://example.org/"},
            "current_time": {},
            "frame_prompt": {"mode": "image", "model": "anima", "idea": PRIVATE_TEXT},
            "list_files": {},
            "code_map": {"query": "main"},
            "read_file": {"path": self.note.name},
            "workspace_checksum": {
                "path": self.note.name,
                "expected_sha256": hashlib.sha256(self.note.read_bytes()).hexdigest(),
            },
            "workspace_compare": {"left": self.note.name, "right": "copy.txt"},
            "search_knowledge": {"query": "marigold"},
            "remember": {"key": "fixture", "value": PRIVATE_TEXT},
            "write_file": {"path": "new.txt", "content": PRIVATE_TEXT},
            "run_command": {"argv": ["pwd"]},
            "inbox_list": {},
            "inbox_search": {"query": "marigold"},
            "inbox_manifest": {},
            "inbox_preview": {"path": self.archive.name},
            "inbox_archive_coverage": {"path": self.archive.name},
            "inbox_move": archive,
            "inbox_ingest": archive,
            "inbox_history": {},
            "inbox_undo": {"id": 1},
            "inbox_instagram_senders": {},
            "learning_qwen4_status": {},
            "learning_prepare_qwen4": {"digest": "a" * 64},
            "runtime_resources": {},
            "library_status": {},
            **{key: {} for key in SECURITY},
        }

    def bound(self, policy):
        executor = ToolExecutor(self.workspace, self.db, self.retriever, policy, inbox=self.org)
        executor.bind_security(self.security)
        return executor

    def invoke(self, name, *, executor=None, args=None, approved=True, ok=True, **kwargs):
        executor = executor or self.tools
        args = self.args[name] if args is None else args
        consent = Mock(return_value=approved)
        if name == "read_page":
            kwargs["page_urls"] = frozenset({"https://example.org/"})
        raw = executor.execute(
            name, args, consent, conversation_id=self.chat, turn_id=self.turn, **kwargs
        )
        reply = json.loads(raw)
        self.assertEqual(reply["ok"], ok, (name, reply))
        if name in CHANGES and (ok or not approved):
            consent.assert_called_once_with(name, args)
        else:
            consent.assert_not_called()
        audit = self.db.recent_audit(1)[0]
        self.assertEqual(
            (audit["tool_name"], audit["conversation_id"], audit["turn_id"]),
            (name, self.chat, self.turn),
        )
        self.assertEqual((audit["approved"], audit["success"]), (int(ok), int(ok)))
        self.assertNotIn(PRIVATE_TEXT, json.dumps(audit))
        self.assertEqual(json.loads(audit["result_preview"])["ok"], ok)
        return reply.get("result") if ok else reply["error"]

    def test_catalog_policy_and_binding(self):
        for executor, expected in (
            (self.cli, self.args.keys() - SECURITY),
            (self.tools, self.args.keys()),
            (self.readonly, self.args.keys() - CHANGES),
        ):
            with self.subTest(policy=executor.policy, tools=len(expected)):
                names = [schema["function"]["name"] for schema in executor.schemas]
                self.assertCountEqual(names, expected)
                self.assertEqual(
                    executor.catalog_access(),
                    {
                        name: {"approval": name in CHANGES, "personal_only": name not in PROJECT}
                        for name in expected
                    },
                )
                for name in names:
                    requested = executor.requested_read_tool(f"Use `{name}`.", set(names))
                    self.assertEqual(requested, None if name in CHANGES else name)
        for name in SECURITY:
            self.invoke(name, executor=self.cli, ok=False)
        self.security.assert_not_called()

    def test_all_reads_work_without_approval_in_both_policies(self):
        reads = self.args.keys() - CHANGES
        for executor in self.tools, self.readonly:
            for name in sorted(reads):
                with self.subTest(tool=name, policy=executor.policy):
                    result = self.invoke(name, executor=executor)
                    self.assertIsNotNone(result)
                    if name == "security_host":
                        self.assertEqual(
                            result["root_used_pct"], test_protection.HOST["root_used_pct"]
                        )
                    elif name == "security_network":
                        self.assertEqual(result["rx_bps"], test_protection.LINK["rx_bps"])
                    elif name == "security_alerts":
                        self.assertEqual(
                            result["ssh_last_15_min"]["sources_with_failure_then_success"], 1
                        )
                        self.assertNotIn("session-tag", json.dumps(result))
                    elif name == "security_devices":
                        self.assertEqual(result["paired_PCs"], 1)
                        self.assertNotIn(test_protection.PC["label"], json.dumps(result))
                    if name in SECURITY | {
                        "library_status",
                        "runtime_resources",
                        "workspace_checksum",
                        "workspace_compare",
                    }:
                        self.assertNotIn(PRIVATE_TEXT, json.dumps(result))
        self.assertEqual(self.metrics.call_count, 2)
        self.assertEqual(self.security.call_count, 2 * len(SECURITY))

    def test_new_reports_track_changes_without_content_or_hardware_labels(self):
        self.assertTrue(self.invoke("workspace_compare")["identical"])
        self.assertTrue(self.invoke("workspace_checksum")["matches"])
        self.note.write_text("New content")
        self.assertFalse(self.invoke("workspace_compare")["identical"])
        self.assertFalse(self.invoke("workspace_checksum")["matches"])
        runtime = self.invoke("runtime_resources")
        self.assertEqual(runtime["ram_available_mib"], 4096)
        self.assertEqual(runtime["gpus"][0]["vram_free_mib"], 4807)
        self.assertNotIn("Fixture", json.dumps(runtime))
        self.assertEqual(self.invoke("library_status")["indexed_records_including_metadata"], 0)
        self.invoke("inbox_ingest")
        self.invoke("remember")
        library = self.invoke("library_status")
        self.assertEqual(library["indexed_records_including_metadata"], 1)
        self.assertEqual(library["imports_by_status"]["complete"], 1)
        self.assertEqual(library["saved_memories"], 1)
        self.assertNotIn(PRIVATE_TEXT, json.dumps(library))
        self.assertNotIn(self.archive.name, json.dumps(library))

    def test_runtime_reports_integrated_idle_and_drive_rates_without_names(self):
        intel = dict(
            name="Fixture Graphics",
            vendor="Intel",
            kind="integrated",
            idle_pct=98.5,
            gpu_pct=None,
            gpu_c=None,
            watts=None,
            vram_total_mib=None,
            vram_used_mib=None,
        )
        drive = dict(
            name="nvme0n1",
            kind="NVMe",
            size_mib=1024000,
            read_mib_s=0.0,
            write_mib_s=None,
            read_mib=48,
            write_mib=32,
        )
        self.metrics.return_value = dict(
            RESOURCES, gpus=[*RESOURCES["gpus"], intel], drives=[drive]
        )
        runtime = self.invoke("runtime_resources")
        self.assertNotIn("Fixture", json.dumps(runtime))
        self.assertNotIn("nvme0n1", json.dumps(runtime))
        self.assertEqual(runtime["gpus"][0]["vram_free_mib"], 4807)
        graphics = runtime["gpus"][1]
        self.assertEqual(graphics["kind"], "integrated")
        self.assertEqual(graphics["idle_pct"], 98.5)
        self.assertIsNone(graphics["gpu_pct"])
        self.assertIsNone(graphics["vram_total_mib"])
        self.assertEqual(
            runtime["drives"],
            [dict(kind="NVMe", size_mib=1024000, read_mib_s=0.0, write_mib_s=None)],
        )

    def test_remote_proposals_stay_limited_to_three_existing_operations(self):
        for name, args in self.args.items():
            with self.subTest(tool=name):
                proposal = json.dumps({"request": {"name": name, "arguments": args}})
                if name in {"list_files", "read_file", "write_file"}:
                    self.assertEqual(parse_proposal(proposal), (name, args))
                else:
                    with self.assertRaises(ValueError):
                        parse_proposal(proposal)

    def test_import_search_project_and_reversible_move(self):
        digest = self.invoke("inbox_preview")["sha256"]
        self.assertEqual(digest, self.args["inbox_ingest"]["sha256"])
        self.assertEqual(self.invoke("inbox_ingest")["records"], 1)
        self.assertEqual(self.invoke("inbox_archive_coverage")["counts"][0]["count"], 1)
        self.assertEqual(len(self.invoke("inbox_manifest")["items"]), 1)
        self.assertIn(PRIVATE_TEXT, self.invoke("search_knowledge")[0]["text"])
        service = ProjectService(self.db)
        project = service.create("Synthetic study")
        filters = {"project_id": project}
        self.assertEqual(self.invoke("search_knowledge", knowledge_filters=filters), [])
        service.link(project, "import", digest)
        self.assertIn(
            PRIVATE_TEXT, self.invoke("search_knowledge", knowledge_filters=filters)[0]["text"]
        )
        moved = self.invoke("inbox_move")
        self.assertFalse(self.archive.exists())
        self.assertEqual(self.invoke("inbox_history")[0], moved)
        self.invoke("inbox_undo", args={"id": moved["id"]})
        self.assertEqual(hashlib.sha256(self.archive.read_bytes()).hexdigest(), digest)

    def test_approved_workspace_memory_and_reviewed_export(self):
        self.invoke("write_file")
        self.assertEqual((self.workspace / "new.txt").read_text(), PRIVATE_TEXT)
        self.invoke("remember")
        self.assertEqual(self.db.list_memories()[0]["value"], PRIVATE_TEXT)
        for label in ("red", "blue"):
            chat = self.db.create_conversation(label)
            turn = self.db.start_turn(chat, {}, [])
            self.db.add_message(chat, "user", "Which flower is " + label + "?", turn_id=turn)
            self.db.add_message(
                chat, "assistant", PRIVATE_TEXT + " " + label, {"rating": "good"}, turn_id=turn
            )
            self.db.finish_turn(turn, "complete")
        preview = self.invoke("learning_qwen4_status")
        self.assertNotIn(PRIVATE_TEXT, json.dumps(preview))
        self.assertEqual((preview["train_count"], preview["evaluation_count"]), (1, 1))
        dataset = self.invoke("learning_prepare_qwen4", args={"digest": preview["digest"]})
        directory = Path(dataset["directory"])
        self.assertEqual(directory.parent, self.root / "learning-datasets")
        for part in "train", "validation":
            self.assertIn(PRIVATE_TEXT, (directory / f"{part}.jsonl").read_text())

    def test_approved_disposable_command(self):
        ready, reason = self.tools.sandbox.doctor()
        if not ready:
            self.skipTest(reason)
        result = self.invoke("run_command")
        self.assertEqual(result["output"].strip(), "/workspace")
        self.assertFalse(result["persistent_changes"])

    def test_denial_and_read_only_block_every_side_effect(self):
        with patch.object(self.tools.sandbox, "run") as command:
            for name in sorted(CHANGES):
                with self.subTest(tool=name):
                    self.invoke(name, approved=False, ok=False)
                    self.invoke(name, executor=self.readonly, ok=False)
            command.assert_not_called()
        self.assertEqual(self.db.list_memories(), [])
        self.assertFalse((self.workspace / "new.txt").exists())
        self.assertFalse((self.root / "learning-datasets").exists())
        self.assertTrue(self.archive.exists())
        self.assertEqual(self.org.manifest()["items"], [])
        self.assertEqual(self.org.history(), [])

    def test_every_tool_rejects_extra_fields_and_honors_cancellation(self):
        cancelled = Event()
        cancelled.set()
        for name, args in self.args.items():
            with self.subTest(tool=name):
                self.invoke(name, args={**args, "unexpected": True}, ok=False)
                self.invoke(name, cancel=cancelled, ok=False)
        self.metrics.assert_not_called()
        self.security.assert_not_called()

    def test_project_scope_blocks_all_personal_calls_at_execution(self):
        project = ProjectService(self.db).create("Isolated")
        for name in sorted(self.args.keys() - PROJECT):
            with self.subTest(tool=name):
                self.invoke(name, knowledge_filters={"project_id": project}, ok=False)
        self.metrics.assert_not_called()
        self.security.assert_not_called()

    def test_undeclared_argument_values_stay_out_of_audit(self):
        self.invoke(
            "security_host",
            args=dict(path=PRIVATE_TEXT, cwd=PRIVATE_TEXT, key=PRIVATE_TEXT),
            ok=False,
        )
        self.security.assert_not_called()

    def test_malformed_values_fail_before_dispatch_or_approval(self):
        for name, args in [
            ("read_file", {"path": "\ud800"}),
            ("write_file", {"path": "bad.txt", "content": "\ud800"}),
            ("run_command", {"argv": ["pwd", "\ud800"]}),
            ("inbox_ingest", {"path": self.archive.name, "sha256": "bad"}),
            ("inbox_move", {"path": self.archive.name, "sha256": "bad"}),
        ]:
            with self.subTest(tool=name):
                self.invoke(name, args=args, ok=False)
