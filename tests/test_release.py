from __future__ import annotations

import http.client
import json
import os
import queue
import socket
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from jarvis.agent import JarvisAgent
from jarvis.approvals import ApprovalBroker
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.ingestion import Ingester, chunk_text, iter_chunks
from jarvis.ollama import OllamaClient, OllamaError
from jarvis.retrieval import Retriever
from jarvis.routing import MODELS, ModelRouter
from jarvis.streaming import Cancelled, MessageAccumulator, StreamError, generation_stats
from jarvis.tools import ToolExecutor
from jarvis.web import Handler, LocalServer, WebApp


class FakeProvider:
    def __init__(self):
        self.received = []
        self.embedding_calls = 0

    def models(self):
        return list(MODELS)

    def embed(self, model, texts):
        self.embedding_calls += 1
        return [[1.0, 0.0] for _ in texts]

    def chat_stream(self, model, messages, tools=None, cancel=None):
        self.received.append(messages.copy())
        prompt = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        if messages[-1]["role"] == "tool":
            yield {"message": {"content": "Tool result received."}, "done": True}
        elif prompt.startswith("write"):
            yield {
                "message": {
                    "tool_calls": [
                        {
                            "function": {
                                "name": "write_file",
                                "arguments": {"path": "approved.txt", "content": "exact content"},
                            }
                        }
                    ]
                },
                "done": True,
            }
        elif prompt == "broken":
            yield {"message": {"content": "Partial answer"}}
        elif prompt == "slow":
            while not cancel.wait(0.01):
                yield {"message": {"content": "."}}
            raise Cancelled("Turn cancelled")
        else:
            for text in ("Hello, ", "Robin. <img src=x onerror=alert(1)>"):
                yield {"message": {"content": text}}
            yield {"done": True}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        # The HTTP server and watcher cleanups must run before deleting the database.
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.settings = Settings(
            self.root,
            self.workspace,
            self.root / "jarvis.sqlite3",
            "http://unused",
            MODELS[0],
            "test-embed",
            4,
            30,
            auto_route=False,
        )
        self.db = Database(self.settings.database)
        self.provider = FakeProvider()
        self.retriever = Retriever(self.db, self.provider, "test-embed")
        self.tools = ToolExecutor(self.workspace, self.db, self.retriever)
        self.agent = JarvisAgent(self.settings, self.db, self.provider, self.retriever, self.tools)

    def execute(self, name, args, approved=True):
        return json.loads(self.tools.execute(name, args, lambda *_: approved))


class MigrationTests(unittest.TestCase):
    def legacy(self, path):
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.executescript((Path(__file__).parent / "fixtures/v0_1_schema.sql").read_text())
            conn.executescript("""
                INSERT INTO conversations VALUES (7,'Old chat','then','then');
                INSERT INTO messages VALUES (9,7,'user','Keep this message','then');
                INSERT INTO memories VALUES (3,'name','Robin','cli','then','then');
                INSERT INTO documents VALUES (4,'/old/notes.md','abc','text/plain','then');
                INSERT INTO chunks VALUES (6,4,0,1,1,'Linux knowledge','[1.0,0.0]','test-embed');
                INSERT INTO audit_log VALUES (8,'write_file','{}',1,1,'saved','then');
            """)

    def test_upgrade_backup_repeat_and_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "old.sqlite3"
            self.legacy(path)
            db = Database(path)
            Database(path)
            self.assertEqual(db.history(7)[0]["content"], "Keep this message")
            self.assertEqual(db.list_memories()[0]["id"], 3)
            self.assertEqual(db.lexical_search("Linux")[0]["id"], 6)
            self.assertEqual(db.embedded_chunks("test-embed")[0]["embedding"], [1.0, 0.0])
            self.assertEqual(len(db.recent_audit()), 1)
            with db.connect() as conn:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 7)
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            backups = list((Path(d) / "backups").glob("*.sqlite3"))
            self.assertEqual(len(backups), 1)
            with closing(sqlite3.connect(backups[0])) as conn, conn:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT count(*) FROM messages").fetchone()[0], 1)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_failed_migration_rolls_back(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "old.sqlite3"
            self.legacy(path)
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("ALTER TABLE messages ADD COLUMN metadata TEXT")
            with self.assertRaises(sqlite3.OperationalError):
                Database(path)
            with closing(sqlite3.connect(path)) as conn, conn:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 0)
                self.assertIsNone(
                    conn.execute("SELECT name FROM sqlite_master WHERE name='turns'").fetchone()
                )
                self.assertEqual(
                    conn.execute("SELECT content FROM messages").fetchone()[0], "Keep this message"
                )

    def test_future_schema_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "future.sqlite3"
            self.legacy(path)
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("PRAGMA user_version=99")
            with self.assertRaisesRegex(RuntimeError, "newer"):
                Database(path)

    def test_backup_and_restore_never_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "old.sqlite3"
            self.legacy(path)
            db = Database(path)
            backup = db.backup(root / "manual.sqlite3")
            with self.assertRaises(FileExistsError):
                db.backup(backup)
            restored = Database.restore(backup, root / "recovered")
            self.assertEqual(Database(restored).history(7), db.history(7))
            with self.assertRaises(FileExistsError):
                Database.restore(backup, root / "recovered")


class RoutingTests(unittest.TestCase):
    def test_all_four_routes(self):
        router = ModelRouter()
        for prompt, expected in [
            ("Hello", MODELS[0]),
            ("Tell me about my workspace", MODELS[1]),
            ("Debug this Python function", MODELS[2]),
            ("Analyze these tradeoffs", MODELS[3]),
        ]:
            with self.subTest(prompt=prompt):
                self.assertEqual(
                    router.choose(prompt, list(MODELS), MODELS[1], memory_gib=28).model, expected
                )

    def test_missing_low_ram_override_and_followup(self):
        router = ModelRouter()
        self.assertTrue(
            router.choose("Debug Python", [MODELS[1]], MODELS[1], memory_gib=28).fallback
        )
        self.assertEqual(
            router.choose("Debug Python", list(MODELS), MODELS[1], memory_gib=7).model, MODELS[0]
        )
        self.assertEqual(
            router.choose(
                "continue", list(MODELS), MODELS[1], memory_gib=28, previous="Debug Python"
            ).model,
            MODELS[2],
        )
        self.assertEqual(
            router.choose("hello", list(MODELS), MODELS[1], override=MODELS[3], memory_gib=1).model,
            MODELS[3],
        )
        with self.assertRaises(ValueError):
            router.choose("hello", [], MODELS[1], override=MODELS[2])
        with self.assertRaises(ValueError):
            router.choose("hello", list(MODELS), MODELS[1], memory_gib=1)


class StreamTests(unittest.TestCase):
    def test_generation_speed_uses_only_native_decode_timings(self):
        self.assertEqual(
            generation_stats(
                {
                    "done": True,
                    "eval_count": 8,
                    "eval_duration": 500_000_000,
                    "prompt_eval_duration": 10_000_000_000,
                    "load_duration": 1_000_000_000,
                }
            ),
            {"generated_tokens": 8, "tokens_per_second": 16.0},
        )
        native = {"predicted_n": 2, "predicted_ms": 50.178, "predicted_per_second": 19.929}
        self.assertEqual(generation_stats({"timings": native})["tokens_per_second"], 19.929)
        self.assertEqual(
            generation_stats({"timings": {"predicted_n": 3, "predicted_ms": 100}}),
            {"generated_tokens": 3, "tokens_per_second": 20.0},
        )
        for chunk in [
            {},
            {"done": True, "prompt_eval_count": 3, "prompt_eval_duration": 100},
            {"done": True, "eval_count": True, "eval_duration": 2},
            {"done": True, "eval_count": 8, "eval_duration": 0},
            {"done": True, "eval_count": 8, "eval_duration": 5e-324},
            {"done": True, "eval_count": 8, "eval_duration": 10**1000},
            {"done": True, "eval_count": 3, "eval_duration": "500"},
            {"timings": {**native, "predicted_n": 1}},
            {"timings": {**native, "predicted_per_second": float("nan")}},
            {"timings": {**native, "predicted_ms": float("inf")}},
        ]:
            with self.subTest(chunk=chunk):
                self.assertIsNone(generation_stats(chunk))

    def test_fragmented_arguments_and_multiple_calls_order(self):
        acc = MessageAccumulator()
        acc.add(
            {
                "content": "First ",
                "tool_calls": [
                    {"function": {"index": 0, "name": "read_file", "arguments": '{"path":'}}
                ],
            }
        )
        acc.add(
            {
                "content": "part",
                "tool_calls": [
                    {"function": {"index": 0, "arguments": '"a.txt"}'}},
                    {"function": {"index": 1, "name": "current_time", "arguments": {}}},
                ],
            }
        )
        result = acc.finish()
        self.assertEqual(result["content"], "First part")
        self.assertEqual(result["tool_calls"][0]["function"]["arguments"], {"path": "a.txt"})
        self.assertEqual(result["tool_calls"][1]["function"]["name"], "current_time")

    def test_incomplete_and_changed_arguments_fail(self):
        acc = MessageAccumulator()
        acc.add({"tool_calls": [{"function": {"name": "write_file", "arguments": '{"path":'}}]})
        with self.assertRaises(StreamError):
            acc.finish()
        acc = MessageAccumulator()
        acc.add(
            {
                "tool_calls": [
                    {"function": {"index": 0, "name": "write_file", "arguments": {"path": "first"}}}
                ]
            }
        )
        with self.assertRaises(StreamError):
            acc.add({"tool_calls": [{"function": {"index": 0, "arguments": {"path": "second"}}}]})
        with self.assertRaises(StreamError):
            MessageAccumulator().add({"content": 123})

    def test_http_ndjson_and_truncation(self):
        class Handler(BaseHTTPRequestHandler):
            response = b'{"message":{"content":"hello"}}\n{"done":true}\n'

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(self.response)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = OllamaClient(f"http://127.0.0.1:{server.server_port}")
            self.assertTrue(list(client.chat_stream(MODELS[0], []))[-1]["done"])
            Handler.response = b'{"message":{"content":"partial"}}\n'
            with self.assertRaises(StreamError):
                list(client.chat_stream(MODELS[0], []))
            Handler.response = b"not-json\n"
            with self.assertRaises(StreamError):
                list(client.chat_stream(MODELS[0], []))
            Handler.response = b'{"done":true,"done_reason":"length"}\n'
            with self.assertRaises(StreamError):
                list(client.chat_stream(MODELS[0], []))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_cancel_interrupts_silent_http_stream(self):
        sent = threading.Event()
        release = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"message":{"content":"start"}}\n')
                self.wfile.flush()
                sent.set()
                release.wait(5)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cancel = threading.Event()
        errors = []

        def consume():
            try:
                list(
                    OllamaClient(f"http://127.0.0.1:{server.server_port}", timeout=10).chat_stream(
                        MODELS[0], [], cancel=cancel
                    )
                )
            except Exception as exc:
                errors.append(exc)

        worker = threading.Thread(target=consume, daemon=True)
        worker.start()
        try:
            self.assertTrue(sent.wait(2))
            cancel.set()
            worker.join(2)
            self.assertFalse(worker.is_alive(), "Cancellation waited for the network timeout")
            self.assertIsInstance(errors[0], Cancelled)
        finally:
            release.set()
            server.shutdown()
            server.server_close()
            thread.join()
            worker.join(2)


class ToolTests(Fixture):
    def test_strict_validation_unknown_audit_and_policy(self):
        for name, args in [
            ("write_file", {"path": "x", "content": "x", "overwrite": "false"}),
            ("read_file", {"path": 1}),
            ("current_time", {"extra": 1}),
            ("read_file", {"path": "x", "max_chars": True}),
            ("missing", {}),
            ("write_file", {"path": "x"}),
            ("current_time", []),
        ]:
            with self.subTest(name=name, args=args):
                self.assertFalse(self.execute(name, args)["ok"])
        self.assertEqual(len(self.db.recent_audit()), 7)
        self.assertFalse((self.workspace / "x").exists())
        self.tools.policy = "read-only"
        self.assertFalse(self.execute("remember", {"key": "x", "value": "x"})["ok"])
        self.assertEqual(self.db.list_memories(), [])

    def test_changed_approval_and_redacted_audit(self):
        args = {"path": "x", "content": "private content"}

        def approve(name, shown):
            shown["content"] = "different"
            return True

        self.assertFalse(json.loads(self.tools.execute("write_file", args, approve))["ok"])
        self.assertFalse((self.workspace / "x").exists())
        self.assertNotIn("private content", json.dumps(self.db.recent_audit()))
        self.assertTrue(self.execute("write_file", args)["ok"])
        self.assertNotIn("private content", json.dumps(self.db.recent_audit()))

    def test_symlinks_hardlinks_special_files_and_overwrite(self):
        secret = self.root / "secret"
        secret.write_text("secret")
        (self.workspace / "sym").symlink_to(secret)
        os.link(secret, self.workspace / "hard")
        os.mkfifo(self.workspace / "fifo")
        for name in ("sym", "hard", "fifo"):
            self.assertFalse(self.execute("read_file", {"path": name})["ok"])
            self.assertFalse(
                self.execute("write_file", {"path": name, "content": "changed", "overwrite": True})[
                    "ok"
                ]
            )
        self.assertEqual(secret.read_text(), "secret")
        self.assertTrue(self.execute("write_file", {"path": "new/note", "content": "first"})["ok"])
        self.assertFalse(
            self.execute("write_file", {"path": "new/note", "content": "second"})["ok"]
        )
        self.assertEqual((self.workspace / "new/note").read_text(), "first")
        self.assertTrue(
            self.execute(
                "write_file", {"path": "new/note", "content": "second", "overwrite": True}
            )["ok"]
        )
        self.assertEqual((self.workspace / "new/note").read_text(), "second")

    def test_symlink_ancestor_swap(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.workspace / "dir").mkdir()

        def approve(*_):
            (self.workspace / "dir").rmdir()
            (self.workspace / "dir").symlink_to(outside)
            return True

        result = json.loads(
            self.tools.execute("write_file", {"path": "dir/note", "content": "unsafe"}, approve)
        )
        self.assertFalse(result["ok"])
        self.assertFalse((outside / "note").exists())

    def test_bounded_read_and_listing(self):
        (self.workspace / "large").write_text("a" * 100000)
        self.assertEqual(
            len(self.execute("read_file", {"path": "large", "max_chars": 30})["result"]["content"]),
            30,
        )
        for i in range(20):
            (self.workspace / str(i)).touch()
        self.assertEqual(len(self.execute("list_files", {"max_entries": 5})["result"]), 5)

    def test_sandbox_absent_never_falls_back(self):
        with (
            patch("jarvis.sandbox.shutil.which", return_value=None),
            patch("jarvis.sandbox.subprocess.Popen") as process,
        ):
            result = self.execute("run_command", {"argv": ["python3", "-c", "print(1)"]})
            self.assertFalse(result["ok"])
            self.assertIn("sandbox unavailable", result["error"])
            process.assert_not_called()

    def require_sandbox(self):
        ok, reason = self.tools.sandbox.doctor()
        if not ok:
            self.skipTest(reason)

    def test_real_sandbox_host_network_environment_and_disposable_writes(self):
        self.require_sandbox()
        secret = self.root / "secret"
        secret.write_text("private")
        (self.workspace / "note").write_text("original")
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        script = f"""import os,socket,pathlib,json
p=pathlib.Path({str(secret)!r})
s=socket.socket();s.settimeout(0.2)
r=s.connect_ex(('127.0.0.1',{listener.getsockname()[1]}))
pathlib.Path('note').write_text('sandbox change')
print(json.dumps({{'host_visible':p.exists(),'network':r==0,'secret_env':os.getenv('JARVIS_TEST_SECRET'),'changed':pathlib.Path('note').read_text(),'proc1':pathlib.Path('/proc/1/comm').read_text().strip()}}))
"""
        try:
            with patch.dict(os.environ, {"JARVIS_TEST_SECRET": "hidden"}):
                result = self.tools.sandbox.run(["python3", "-c", script])
            self.assertEqual(result["returncode"], 0, result)
            data = json.loads(result["output"])
            self.assertFalse(data["host_visible"])
            self.assertFalse(data["network"])
            self.assertIsNone(data["secret_env"])
            self.assertEqual(data["changed"], "sandbox change")
            self.assertEqual((self.workspace / "note").read_text(), "original")
        finally:
            listener.close()

    def test_real_sandbox_timeout_output_memory_and_scratch_limits(self):
        self.require_sandbox()
        result = self.tools.sandbox.run(["python3", "-c", "while True: pass"], timeout=0.25)
        self.assertEqual(result["stopped"], "timeout")
        result = self.tools.sandbox.run(
            ["python3", "-c", 'while True: print("x"*4096)'], output_limit=1000
        )
        self.assertEqual(len(result["output"]), 1000)
        self.assertEqual(result["stopped"], "output limit")
        result = self.tools.sandbox.run(["python3", "-c", "x=bytearray(1024**3)"])
        self.assertNotEqual(result["returncode"], 0)
        self.assertIn("MemoryError", result["output"])
        result = self.tools.sandbox.run(
            [
                "python3",
                "-c",
                'import os,resource,json;print(json.dumps([resource.getrlimit(resource.RLIMIT_NPROC)[0],os.statvfs("/tmp").f_blocks*os.statvfs("/tmp").f_frsize]))',
            ]
        )
        self.assertEqual(json.loads(result["output"]), [128, 67108864])


class ApprovalTests(unittest.TestCase):
    def run_request(self, broker, cancel=None):
        emitted = queue.Queue()
        results = []
        cancel = cancel or threading.Event()
        thread = threading.Thread(
            target=lambda: results.append(
                broker.request("write_file", {"path": "a", "content": "exact"}, emitted.put, cancel)
            )
        )
        thread.start()
        return emitted.get(timeout=1), thread, results, cancel

    def test_exact_once_and_changed_digest(self):
        broker = ApprovalBroker(1)
        item, thread, results, _ = self.run_request(broker)
        with self.assertRaises(ValueError):
            broker.resolve(item["id"], "wrong", True)
        broker.resolve(item["id"], item["digest"], True)
        with self.assertRaises(ValueError):
            broker.resolve(item["id"], item["digest"], True)
        thread.join(2)
        self.assertEqual(results, [True])

    def test_timeout_denial_and_disconnect(self):
        broker = ApprovalBroker(0.05)
        item, thread, results, _ = self.run_request(broker)
        thread.join(1)
        self.assertEqual(results, [False])
        with self.assertRaises(ValueError):
            broker.resolve(item["id"], item["digest"], True)
        for disconnect in (False, True):
            broker = ApprovalBroker(1)
            item, thread, results, cancel = self.run_request(broker)
            if disconnect:
                cancel.set()
            else:
                broker.resolve(item["id"], item["digest"], False)
            thread.join(2)
            self.assertEqual(results, [False])


class AgentTests(Fixture):
    def test_generation_speed_is_scoped_to_each_reply_and_excluded_from_prompts(self):
        original = self.provider.chat_stream

        def measured(model, messages, tools, cancel):
            for chunk in original(model, messages, tools, cancel):
                if chunk.get("done"):
                    count = 6 if messages[-1]["role"] == "tool" else 3
                    chunk.update(eval_count=count, eval_duration=1_000_000_000)
                yield chunk

        events = []
        cid = self.agent.new_conversation()
        self.provider.chat_stream = measured
        self.agent.ask("write", cid, lambda *_: False, on_event=events.append)
        stats = [e for e in events if e["type"] == "generation_stats"]
        self.assertEqual([e["generated_tokens"] for e in stats], [3, 6])
        self.assertTrue(all(e["final"] for e in stats))
        self.assertLess(
            events.index(stats[0]), next(i for i, e in enumerate(events) if e["type"] == "tool")
        )
        replies = [r for r in self.db.transcript(cid)["messages"] if r["role"] == "assistant"]
        self.assertEqual(
            [r["metadata"]["generation_stats"]["tokens_per_second"] for r in replies], [3, 6]
        )
        for group in [*self.provider.received, self.db.context_history(cid, 30, 18000)]:
            self.assertTrue(all("generation_stats" not in message for message in group))

    def test_throttled_progress_and_interrupted_reply_have_no_final_counter(self):
        def interrupted(*args):
            for count in range(2, 10):
                yield {
                    "message": {"content": "x"},
                    "timings": {"predicted_n": count, "predicted_ms": 100},
                }

        cid = self.agent.new_conversation()
        events = []
        self.provider.chat_stream = interrupted
        with patch("jarvis.agent.monotonic", return_value=10.0), self.assertRaises(StreamError):
            self.agent.ask("Explain the note", cid, lambda *_: False, on_event=events.append)
        stats = [e for e in events if e["type"] == "generation_stats"]
        self.assertEqual(
            stats,
            [
                {
                    "type": "generation_stats",
                    "generated_tokens": 2,
                    "tokens_per_second": 10.0,
                    "final": False,
                }
            ],
        )
        partial = self.db.transcript(cid)["messages"][-1]
        self.assertEqual(partial["metadata"], {"partial": True})

    def test_history_tools_sources_and_resume(self):
        note = self.workspace / "note.md"
        note.write_text("Linux laptop knowledge")
        Ingester(self.db, self.provider, "test-embed").ingest(note)
        cid = self.agent.new_conversation("history")
        answer = self.agent.ask("write a note", cid, lambda *_: True)
        transcript = self.db.transcript(cid)
        self.assertEqual(answer, "Tool result received.")
        self.assertEqual(
            [m["role"] for m in transcript["messages"]], ["user", "assistant", "tool", "assistant"]
        )
        source = transcript["turns"][0]["sources"][0]
        self.assertTrue(source["source_id"].startswith("K"))
        self.assertEqual(transcript["turns"][0]["status"], "complete")
        self.assertEqual(self.db.recent_audit()[0]["conversation_id"], cid)
        note.write_text("replacement")
        Ingester(self.db, self.provider, "test-embed").ingest(note)
        self.assertEqual(self.db.transcript(cid)["turns"][0]["sources"][0], source)
        self.agent.ask("continue", cid, lambda *_: False)
        self.assertIn("tool", [m["role"] for m in self.provider.received[-1]])
        self.db.rename_conversation(cid, "Renamed")
        self.assertEqual(self.db.conversation(cid)["title"], "Renamed")

    def test_legacy_reasoning_is_not_replayed_and_original_rows_are_unchanged(self):
        cid = self.agent.new_conversation()
        key = self.db.start_turn(cid, {}, [])
        self.db.add_message(cid, "user", "Question", turn_id=key)
        self.db.add_message(cid, "assistant", "Answer", {"thinking": "old trace"}, key)
        self.db.finish_turn(key, "complete")
        before = self.db.transcript(cid)
        self.assertIn("old trace", str(before))
        self.assertEqual(
            self.db.context_history(cid, 20, 18000),
            [{"role": "user", "content": "Question"}, {"role": "assistant", "content": "Answer"}],
        )
        self.assertEqual(self.db.transcript(cid), before)

    def test_streamed_reasoning_stays_out_of_transcripts_and_future_turns(self):
        cid = self.agent.new_conversation()
        with patch.object(
            self.provider,
            "chat_stream",
            return_value=iter(
                [
                    {"message": {"thinking": "trace sentinel", "content": ""}},
                    {"message": {"content": "Visible answer."}, "done": True},
                ]
            ),
        ):
            self.agent.ask("hello", cid, lambda *_: False)
        self.assertNotIn("trace sentinel", str(self.db.transcript(cid)))
        self.assertNotIn("trace sentinel", str(self.db.context_history(cid, 20, 18000)))
        self.assertIn("Visible answer.", str(self.db.transcript(cid)))

    def test_empty_index_avoids_embedding(self):
        cid = self.agent.new_conversation()
        self.agent.ask("hello", cid, lambda *_: False)
        self.assertEqual(self.provider.embedding_calls, 0)

    def test_broken_turn_saved_and_excluded_from_future_context(self):
        cid = self.agent.new_conversation()
        with self.assertRaises(StreamError):
            self.agent.ask("broken", cid, lambda *_: True)
        transcript = self.db.transcript(cid)
        self.assertEqual(transcript["turns"][0]["status"], "error")
        self.assertTrue(transcript["messages"][-1]["metadata"]["partial"])
        self.assertEqual(self.db.context_history(cid, 20, 18000), [])
        self.assertEqual(self.db.recent_audit(), [])

    def test_incomplete_tool_stream_has_no_side_effect(self):
        def broken(*args):
            yield {
                "message": {
                    "tool_calls": [
                        {
                            "function": {
                                "name": "write_file",
                                "arguments": {"path": "unsafe", "content": "x"},
                            }
                        }
                    ]
                }
            }

        self.provider.chat_stream = broken
        with self.assertRaises(StreamError):
            self.agent.ask("write", self.agent.new_conversation(), lambda *_: True)
        self.assertFalse((self.workspace / "unsafe").exists())

    def test_cancel_records_partial_and_prevents_write(self):
        cancel = threading.Event()
        cid = self.agent.new_conversation()

        def event(item):
            if item["type"] == "delta":
                cancel.set()

        with self.assertRaises(Cancelled):
            self.agent.ask("slow", cid, lambda *_: True, on_event=event, cancel=cancel)
        self.assertEqual(self.db.transcript(cid)["turns"][0]["status"], "cancelled")
        self.assertEqual(self.db.recent_audit(), [])

    def test_context_never_starts_with_orphan_tool_result(self):
        cid = self.agent.new_conversation()
        self.agent.ask("write", cid, lambda *_: False)
        self.assertEqual(self.db.context_history(cid, 2, 18000), [])
        self.assertEqual(self.db.context_history(cid, 30, 1), [])
        self.assertEqual(self.db.context_history(cid, 30, 18000)[0]["role"], "user")


class IngestionTests(Fixture):
    def test_chunk_stream_preserves_line_separators_and_overlap_before_long_lines(self):
        cases = [
            ("\r\nα\n\x1cβ\rγ\vδ\u2028\u2029", 5, 1, [(1, 3, "α"), (3, 5, "β\nγ"), (5, 7, "γ\nδ")]),
            (
                "a\nb\nc\n0123456789\nend",
                7,
                2,
                [
                    (1, 3, "a\nb\nc"),
                    (2, 3, "b\nc"),
                    (3, 3, "c"),
                    (4, 4, "0123456"),
                    (4, 4, "789"),
                    (5, 5, "end"),
                ],
            ),
            ("x\ny\nz\n", 4, 0, [(1, 2, "x\ny"), (3, 3, "z")]),
            ("\r\n\u2028", 1, 4, []),
            ("\r\nHello\u0085", 100, 2, [(1, 2, "Hello")]),
        ]
        for text, size, overlap, expected in cases:
            rows = [
                dict(ordinal=i, start_line=a, end_line=b, text=t)
                for i, (a, b, t) in enumerate(expected)
            ]
            self.assertEqual(list(iter_chunks(text, size, overlap)), rows)
            self.assertEqual(chunk_text(text, size, overlap), rows)

    def test_chunk_stream_only_consumes_one_window_and_lookahead(self):
        def guarded():
            yield 1, "abc"
            yield 2, "def"
            raise AssertionError("Read beyond the next chunk")

        with patch("jarvis.ingestion._line_pieces", return_value=guarded()):
            first = next(iter_chunks("abc\ndef\nghi", max_chars=4))
        self.assertEqual(first, dict(ordinal=0, start_line=1, end_line=1, text="abc"))

    def test_long_lines_bounded_with_original_line_provenance(self):
        chunks = chunk_text("x" * 5000 + "\nsecond line", max_chars=100)
        self.assertTrue(all(len(c["text"]) <= 100 for c in chunks))
        self.assertEqual(chunks[0]["start_line"], 1)
        self.assertEqual(chunks[-1]["end_line"], 2)

    def test_unchanged_document_gets_missing_embeddings(self):
        note = self.workspace / "note.md"
        note.write_text("Linux note")
        with patch.object(self.provider, "embed", side_effect=OllamaError("offline")):
            self.assertFalse(
                Ingester(self.db, self.provider, "test-embed").ingest(note)[0].embedded
            )
        self.assertTrue(Ingester(self.db, self.provider, "test-embed").ingest(note)[0].embedded)
        self.assertEqual(
            Ingester(self.db, self.provider, "test-embed").ingest(note)[0].status, "unchanged"
        )
        self.assertTrue(Ingester(self.db, self.provider, "new-embed").ingest(note)[0].embedded)

    def test_large_embeddings_are_staged_in_order_before_database_write(self):
        note = self.workspace / "long.md"
        note.write_text("x" * 47000)
        sent = []

        def embed(model, texts):
            self.assertLessEqual(len(texts), 16)
            with self.db.connect() as connection:
                connection.execute("PRAGMA busy_timeout=0")
                connection.execute("BEGIN IMMEDIATE")
            vectors = [[i + 0.25, -0.1] for i in range(len(sent), len(sent) + len(texts))]
            sent.extend(vectors)
            return vectors

        with (
            patch.object(self.provider, "embed", side_effect=embed),
            patch("jarvis.ingestion.EMBEDDING_SPOOL_BYTES", 1),
        ):
            result = Ingester(self.db, self.provider, "fixture").ingest(note)[0]
        self.assertGreater(result.chunks, 32)
        self.assertTrue(result.embedded)
        rows = sorted(self.db.embedded_chunks("fixture"), key=lambda row: row["ordinal"])
        self.assertEqual([row["embedding"] for row in rows], sent)

    def test_late_embedding_failure_never_publishes_partial_vectors(self):
        note = self.workspace / "long.txt"
        note.write_text("x" * 30000)
        ingest = Ingester(self.db, self.provider, "fixture")
        with patch.object(self.provider, "embed", side_effect=[[[1]] * 16, []]):
            result = ingest.ingest(note)[0]
        self.assertGreater(result.chunks, 16)
        self.assertFalse(result.embedded)
        self.assertEqual(self.db.embedded_chunks("fixture"), [])
        self.assertTrue(ingest.ingest(note)[0].embedded)
        with patch.object(self.provider, "embed", side_effect=[[[1]] * 16, OllamaError("offline")]):
            retry = ingest.ingest(note, force=True)[0]
        self.assertEqual(retry.status, "unchanged; embedding unavailable")
        self.assertEqual(len(self.db.embedded_chunks("fixture")), result.chunks)

    def test_truncated_embedding_spool_rolls_back_replacement(self):
        rows = chunk_text("x" * 5000)
        self.db.replace_document("sample", "old", "text/plain", rows)
        with self.assertRaises(ValueError):
            self.db.replace_document(
                "sample", "new", "text/plain", rows, encoded_embeddings=iter(["[0.5]"])
            )
        self.assertEqual(self.db.document_hash("sample"), "old")

    def test_file_error_does_not_abort_directory(self):
        (self.workspace / "a.pdf").write_bytes(b"bad pdf")
        (self.workspace / "b.txt").write_text("Good note")
        results = Ingester(self.db, self.provider, "test-embed").ingest(self.workspace)
        self.assertTrue(results[0].status.startswith("error:"))
        self.assertEqual(results[1].status, "ingested")


class WebTests(Fixture):
    def setUp(self):
        super().setUp()
        self.app = WebApp(self.agent, "t" * 40)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        for job in self.app.jobs.values():
            job.cancel.set()
            job.done.wait(2)
        super().tearDown()

    def test_abandoned_agent_poll_still_records_rejection_without_retry(self):
        handler = object.__new__(Handler)
        handler.server = self.server
        handler.path = "/api/agents/job"
        for error in (BrokenPipeError, ConnectionResetError, TimeoutError):
            handler.close_connection = False
            with (
                self.subTest(error=error),
                patch.object(
                    handler, "_guard", side_effect=PermissionError("Authentication required")
                ),
                patch.object(self.app.protection, "rejected") as rejected,
                patch.object(handler, "_json", side_effect=error) as send,
            ):
                handler.do_GET()
                rejected.assert_called_once_with()
                send.assert_called_once_with({"error": "Authentication required"}, 403)
                self.assertTrue(handler.close_connection)

    def request(self, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        auth = {"Authorization": "Bearer " + self.app.token, **(headers or {})}
        if body is not None:
            auth["Content-Type"] = "application/json"
        connection.request(
            "GET" if body is None else "POST",
            path,
            json.dumps(body) if body is not None else None,
            auth,
        )
        response = connection.getresponse()
        raw = response.read()
        status = response.status
        head = dict(response.getheaders())
        connection.close()
        return status, raw, head

    def test_reasoning_owner_preference_survives_invalid_requests(self):
        def effort():
            code, data, _ = self.request("/api/status")
            self.assertEqual(code, 200)
            return json.loads(data)["reasoning"]

        self.assertEqual(effort(), "low")
        url = "/api/reasoning"
        high = {"reasoning": "high"}
        for token in ("", self.app.agent_token):
            code, _, _ = self.request(url, high, {"Authorization": "Bearer " + token})
            self.assertEqual(code, 403)
        self.assertEqual(effort(), "low")
        code, data, _ = self.request(url, high)
        self.assertEqual((code, json.loads(data)), (200, high))
        for invalid in ({}, {"reasoning": "off"}, {"reasoning": True}, {**high, "model": "x"}):
            self.assertEqual(self.request(url, invalid)[0], 400)
        self.assertEqual(effort(), "high")
        code, data, _ = self.request(url)
        self.assertEqual((code, json.loads(data)), (200, high))
        self.assertFalse(self.app.jobs)
        self.assertEqual(self.request(url, {"reasoning": "low"})[0], 200)
        self.assertEqual(effort(), "low")

    def test_legacy_think_hint_is_validated_and_resets_between_jobs(self):
        base = {"prompt": "Compare these numbers", "model": "jarvis-qwen4:latest"}
        for invalid in ({"think": "false"}, {"think": 1}, {"think": True, "model": MODELS[0]}):
            code, _, _ = self.request("/api/chat", {**base, **invalid})
            self.assertEqual(code, 400)
        self.assertFalse(self.app.jobs)
        with patch.object(self.agent, "ask", return_value="Done") as ask:
            for choice in ({"think": True}, {}):
                code, data, _ = self.request("/api/chat", {**base, **choice})
                self.assertEqual(code, 202, data)
                job = self.app.jobs[json.loads(data)["id"]]
                job.attached.set()
                self.assertTrue(job.done.wait(3))
                self.assertEqual(ask.call_args.kwargs.get("think", False), bool(choice))

    def test_auth_host_origin_fetch_site_and_static_headers(self):
        for headers in (
            {"Authorization": ""},
            {"Host": "attacker.example"},
            {"Origin": "https://attacker.example"},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            self.assertEqual(self.request("/api/memories", headers=headers)[0], 403)
        status, raw, headers = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertNotIn(self.app.token.encode(), raw)
        status, raw, asset_headers = self.request("/shell.js")
        self.assertEqual(status, 200)
        self.assertEqual(asset_headers["Content-Type"], "text/javascript; charset=utf-8")
        self.assertEqual(
            asset_headers["Content-Security-Policy"], headers["Content-Security-Policy"]
        )
        self.assertNotIn(self.app.token.encode(), raw)
        self.assertEqual(self.request("/shell.js", headers={"Host": "attacker.example"})[0], 403)
        self.assertEqual(self.request("/api/memories")[0], 200)
        self.assertEqual(
            self.request("/api/memory", {"key": "x", "value": "v", "surprise": True})[0], 400
        )

    def test_explicit_memory_rename_and_export(self):
        token = json.loads(self.request("/api/memory-snapshot")[1])["new_memory_token"]
        self.assertEqual(
            self.request("/api/memory", {"key": "name", "value": "Robin", "review_token": token})[
                0
            ],
            200,
        )
        self.assertEqual(
            self.request("/api/memory", {"key": "name", "value": "Stale", "review_token": token})[
                0
            ],
            400,
        )
        self.assertEqual(
            self.request("/api/memory", {"key": "name", "delete": True, "review_token": token})[0],
            400,
        )
        fact = json.loads(self.request("/api/memories")[1])[0]
        self.assertEqual(fact["value"], "Robin")
        self.assertEqual(
            self.request(
                "/api/memory", {"key": "name", "delete": True, "review_token": fact["review_token"]}
            )[0],
            200,
        )
        cid = self.agent.new_conversation()
        self.assertEqual(self.request("/api/rename", {"id": cid, "title": "Updated"})[0], 200)
        self.assertEqual(
            json.loads(self.request(f"/api/conversations/{cid}")[1])["title"], "Updated"
        )

    def attach(self, job):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        connection.request(
            "GET", "/api/events/" + job["id"], headers={"Authorization": "Bearer " + self.app.token}
        )
        return connection, connection.getresponse()

    def test_stream_approval_denial_replay_and_busy(self):
        status, raw, _ = self.request("/api/chat", {"prompt": "write"})
        self.assertEqual(status, 202)
        job = json.loads(raw)
        self.assertEqual(self.request("/api/chat", {"prompt": "other"})[0], 400)
        connection, response = self.attach(job)
        approval = None
        try:
            while True:
                event = json.loads(response.readline())
                if event["type"] == "approval":
                    approval = event
                    self.assertFalse((self.workspace / "approved.txt").exists())
                    decision = {"id": event["id"], "digest": event["digest"], "allow": False}
                    self.assertEqual(self.request("/api/approve", decision)[0], 200)
                    self.assertEqual(self.request("/api/approve", decision)[0], 400)
                if event["type"] in {"done", "error"}:
                    break
        finally:
            connection.close()
        self.assertIsNotNone(approval)
        self.assertFalse((self.workspace / "approved.txt").exists())
        self.assertFalse(self.db.recent_audit()[0]["approved"])

    def test_disconnect_revokes_pending_approval(self):
        job = json.loads(self.request("/api/chat", {"prompt": "write"})[1])
        connection, response = self.attach(job)
        while True:
            event = json.loads(response.readline())
            if event["type"] == "approval":
                break
        response.close()
        connection.close()
        running = self.app.jobs[job["id"]]
        self.assertTrue(running.done.wait(5))
        self.assertFalse((self.workspace / "approved.txt").exists())
        self.assertEqual(
            self.request(
                "/api/approve", {"id": event["id"], "digest": event["digest"], "allow": True}
            )[0],
            400,
        )


if __name__ == "__main__":
    unittest.main()
