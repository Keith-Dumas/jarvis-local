"""Prompt-only compression must preserve the transcript and tool boundaries."""

import json
from contextlib import contextmanager
from unittest.mock import patch

import test_release

from jarvis import qwen4
from jarvis.agent import INBOX_READS, compact_search_history

SEARCH = "search_knowledge"
PAIR = [{"role": "user", "content": "Find a tree"}, {"role": "assistant", "content": "Cedar [K1]"}]


class CompactContextTests(test_release.Fixture):
    def turn(self, results, *, final=True, status="complete", conversation=None):
        cid = conversation or self.agent.new_conversation()
        tid = self.db.start_turn(cid, {}, [{"source_id": "K1", "text": "cedar"}])
        self.db.add_message(cid, "user", PAIR[0]["content"], turn_id=tid)
        calls = [{"function": {"name": name, "arguments": {}}} for name, _ in results]
        self.db.add_message(cid, "assistant", "", {"tool_calls": calls}, tid)
        for name, text in results:
            self.db.add_message(cid, "tool", text, {"tool_name": name}, tid)
        if final:
            self.db.add_message(cid, "assistant", PAIR[1]["content"], turn_id=tid)
        if status:
            self.db.finish_turn(tid, status)
        return cid

    def history(self, cid, budget=200000, limit=20):
        return self.db.context_history(
            cid, limit, budget, compact=compact_search_history, minify_tools=INBOX_READS
        )

    def test_budget_only_charges_retained_messages_and_never_splits_turns(self):
        cid = self.turn([(SEARCH, "x" * 70000), (SEARCH, "y" * 70000)])
        saved = self.db.transcript(cid)
        budget = len(json.dumps(PAIR))
        self.assertEqual(self.db.context_history(cid, 20, budget), [])
        self.assertEqual(self.history(cid, budget), PAIR)
        self.assertEqual(self.history(cid, budget - 1), [])
        self.assertEqual(self.history(cid, limit=4), [])
        self.assertEqual(self.db.transcript(cid), saved)
        self.turn([(SEARCH, "ignored")], status="cancelled", conversation=cid)
        self.turn([(SEARCH, "in progress")], status=None, conversation=cid)
        self.assertEqual(self.history(cid), PAIR)

    def test_real_agent_prompt_keeps_history_when_old_search_body_would_overflow(self):
        cid = self.turn([(SEARCH, "x" * 500000)])
        with (
            patch.object(self.provider, "models", return_value=[qwen4.MODEL]),
            patch("jarvis.routing.available_memory_gib", return_value=40),
            patch.object(self.agent.retriever, "search", return_value=[]),
        ):
            self.agent.ask("Which tree?", cid, lambda *_: False, model=qwen4.MODEL)
        self.assertEqual(self.provider.received[-1][1:-1], PAIR)

    def test_mixed_or_incomplete_calls_preserved_and_charged_in_full(self):
        for results, final in (
            ([(SEARCH, "row"), ("inbox_list", "[ 123 ]"), ("write_file", "[ 456 ]")], True),
            ([(SEARCH, "row")], False),
            ([("inbox_preview", "unstructured output")], True),
        ):
            with self.subTest(results=results, final=final):
                cid = self.turn(results, final=final)
                raw = self.db.context_history(cid, 20, 200000)
                budget = len(json.dumps(raw))
                self.assertEqual(self.history(cid, budget), raw)
                self.assertEqual(self.history(cid, budget - 1), [])

    def test_minify_json_only_outside_strings_and_only_for_native_prompts(self):
        body = '{ "path": "a  b 🌲\\n.txt", "digest": "123  abc", "value": 1.20e-5 }'
        cid = self.turn([("inbox_preview", body)])
        raw = self.db.context_history(cid, 20, 200000)
        expected = '{"path":"a  b 🌲\\n.txt","digest":"123  abc","value":1.20e-5}'
        self.assertEqual(raw[2]["content"], body)
        native = self.history(cid)
        self.assertEqual(native[2]["content"], expected)
        self.assertEqual(self.history(cid, len(json.dumps(native, ensure_ascii=False))), native)
        self.assertEqual(self.db.transcript(cid)["messages"][2]["content"], body)

    def test_skipped_result_text_does_not_cross_sqlite_boundary(self):
        cid = self.turn([(SEARCH, "x" * 70000)])
        connect = self.db.connect

        def decode(raw):
            self.assertLess(len(raw), 70000)
            return raw.decode()

        @contextmanager
        def watch_reads():
            with connect() as connection:
                connection.text_factory = decode
                yield connection

        with patch.object(self.db, "connect", watch_reads):
            self.assertEqual(self.history(cid), PAIR)

    def test_search_cannot_drop_results_across_turn_boundaries(self):
        cid = self.turn([(SEARCH, "preserve me")], final=False)
        self.db.add_message(cid, "assistant", "Unrelated reply")
        self.assertEqual(self.history(cid), self.db.context_history(cid, 20, 200000))

    def test_completed_build_keeps_receipt_without_stale_code(self):
        cid = self.agent.new_conversation()
        tid = self.db.start_turn(cid, {"task": "workspace"}, [])
        self.db.add_message(cid, "user", "Make demo.py", turn_id=tid)
        calls = [
            {
                "function": {
                    "name": "write_file",
                    "arguments": {"path": "demo.py", "content": "# old" * 8000},
                }
            }
        ]
        self.db.add_message(cid, "assistant", "", {"tool_calls": calls}, tid)
        self.db.add_message(cid, "tool", '{"ok":true}', {"tool_name": "write_file"}, tid)
        receipt = "Saved demo.py. Syntax check failed."
        self.db.add_message(
            cid,
            "assistant",
            receipt,
            {"build_checks": [{"path": "demo.py", "success": False}]},
            tid,
        )
        self.db.finish_turn(tid, "complete")
        original = self.db.transcript(cid)
        groups = []
        compact = self.db.context_history(
            cid, 20, 300, compact=compact_search_history, compact_builds=True, group_sizes=groups
        )
        self.assertEqual([item["content"] for item in compact], ["Make demo.py", receipt])
        self.assertEqual(groups, [(2, len(json.dumps(compact)))])
        self.assertEqual(self.history(cid, budget=300), [])
        self.assertEqual(self.db.transcript(cid), original)

    def test_mixed_search_and_workspace_action_keep_both(self):
        cid = self.turn([("inbox_search", "abc"), ("write_file", "saved")])
        self.assertEqual(
            self.db.context_history(
                cid, 20, 5000, compact=compact_search_history, compact_builds=True
            ),
            self.db.context_history(cid, 20, 5000),
        )
