from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from jarvis.agent import JarvisAgent
from jarvis.cli import is_exit_command
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.ingestion import Ingester, chunk_text
from jarvis.retrieval import Retriever, cosine_similarity
from jarvis.tools import ToolExecutor


class FakeOllama:
    def embed(self, model, texts):
        vectors = []
        for text in texts:
            lowered = text.lower()
            vectors.append(
                [
                    float(lowered.count("linux")),
                    float(lowered.count("python")),
                    1.0,
                ]
            )
        return vectors


class FakeAgentOllama(FakeOllama):
    def __init__(self):
        self.turn = 0

    def chat(self, model, messages, tools):
        self.turn += 1
        if self.turn == 1:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "function": {
                            "name": "current_time",
                            "arguments": {},
                        }
                    }
                ],
            }
        self.last_messages = list(messages)
        return {"role": "assistant", "content": "The clock was checked."}


class JarvisTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.database = Database(self.root / "jarvis.sqlite3")
        self.ollama = FakeOllama()
        self.retriever = Retriever(self.database, self.ollama, "fake-embed")

    def tearDown(self):
        self.temp.cleanup()

    def test_memory_round_trip(self):
        self.database.upsert_memory("name", "Robin")
        self.database.upsert_memory("name", "Robin Banks")
        memories = self.database.list_memories()
        self.assertEqual(len(memories), 1)
        self.assertEqual(memories[0]["value"], "Robin Banks")
        self.assertTrue(self.database.delete_memory("name"))

    def test_ingestion_and_hybrid_search(self):
        note = self.workspace / "notes.md"
        note.write_text("Linux servers are useful.\nPython automates server tasks.")
        results = Ingester(self.database, self.ollama, "fake-embed").ingest(note)
        self.assertEqual(results[0].chunks, 1)
        self.assertTrue(results[0].embedded)
        found = self.retriever.search("Linux", limit=2)
        self.assertTrue(found)
        self.assertEqual(found[0]["path"], str(note.resolve()))

    def test_path_escape_is_blocked(self):
        tools = ToolExecutor(self.workspace, self.database, self.retriever)
        result = tools.execute("read_file", {"path": "../secret.txt"}, lambda _name, _args: True)
        self.assertIn("escapes", result)

    def test_write_needs_approval(self):
        tools = ToolExecutor(self.workspace, self.database, self.retriever)
        denied = tools.execute(
            "write_file",
            {"path": "hello.txt", "content": "hello"},
            lambda _name, _args: False,
        )
        self.assertIn("denied", denied)
        self.assertFalse((self.workspace / "hello.txt").exists())
        allowed = tools.execute(
            "write_file",
            {"path": "hello.txt", "content": "hello"},
            lambda _name, _args: True,
        )
        self.assertIn('"ok": true', allowed)
        self.assertEqual((self.workspace / "hello.txt").read_text(), "hello")

    def test_command_allowlist(self):
        tools = ToolExecutor(self.workspace, self.database, self.retriever)
        result = tools.execute(
            "run_command", {"argv": ["rm", "-rf", "."]}, lambda _name, _args: True
        )
        self.assertIn("not allowlisted", result)

    def test_command_path_is_blocked(self):
        tools = ToolExecutor(self.workspace, self.database, self.retriever)
        result = tools.execute(
            "run_command",
            {"argv": ["/tmp/python3", "example.py"]},
            lambda _name, _args: True,
        )
        self.assertIn("Command paths are not allowed", result)

    def test_agent_completes_a_tool_loop(self):
        settings = Settings(
            home=self.root,
            workspace=self.workspace,
            database=self.root / "jarvis.sqlite3",
            ollama_url="http://unused",
            chat_model="fake-chat",
            embed_model="fake-embed",
            max_tool_rounds=3,
            history_limit=10,
        )
        fake = FakeAgentOllama()
        tools = ToolExecutor(self.workspace, self.database, self.retriever)
        agent = JarvisAgent(settings, self.database, fake, self.retriever, tools)
        conversation = agent.new_conversation("test")
        response = agent.ask("What time is it?", conversation, lambda _n, _a: False)
        self.assertEqual(response, "The clock was checked.")
        self.assertEqual(fake.last_messages[-1]["role"], "tool")
        self.assertIn('"ok": true', fake.last_messages[-1]["content"])
        system_prompt = fake.last_messages[0]["content"]
        self.assertIn(str(self.workspace), system_prompt)
        self.assertIn("fake-chat", system_prompt)

    def test_exit_aliases(self):
        for value in ("q", "Q", "quit", "exit", "/q", "/quit", "/exit"):
            self.assertTrue(is_exit_command(value))
        self.assertFalse(is_exit_command("question"))

    def test_chunking_and_cosine(self):
        chunks = chunk_text("a\nb\nc\nd", max_chars=3, overlap_lines=1)
        self.assertGreaterEqual(len(chunks), 2)
        self.assertAlmostEqual(cosine_similarity([1, 0], [1, 0]), 1.0)
        self.assertAlmostEqual(cosine_similarity([1, 0], [0, 1]), 0.0)


if __name__ == "__main__":
    unittest.main()
