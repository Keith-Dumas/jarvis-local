"""Model-visible tool JSON and retained evidence describe the same excerpts."""

import copy
import json
import unittest
from threading import Event
from unittest.mock import patch

import test_release

from jarvis import qwen4
from jarvis.agent import prompt_conversation
from jarvis.import_service import ImportService
from jarvis.projects import ProjectService
from jarvis.streaming import Cancelled
from jarvis.tool_evidence import nearby_snapshot, prepare_search_result


def primary(index=1, text="Primary statement", **extra):
    return {
        "source_id": "K" + f"{index:016x}",
        "record_id": f"{index:032x}",
        "title": "Conversation",
        "path": "import://export/conversation",
        "start_line": 3,
        "end_line": 99,
        "text": text,
        "author": "Robin",
        "role": "user",
        "author_is_self": True,
        "platform": "instagram",
        "thread_id": "thread-one",
        "occurred_at": "2026-01-02T10:20:30Z",
        **extra,
    }


def neighbor(index=2, text="Other participant's reply"):
    return {
        "id": f"{index:032x}",
        "title": "Conversation",
        "content": text,
        "author": "Other participant",
        "role": "",
        "author_is_self": False,
        "platform": "instagram",
        "thread_id": "thread-one",
        "occurred_at": "2026-01-02T10:20:31Z",
    }


class SearchPayloadTests(unittest.TestCase):
    def prepare(self, sources, **kwargs):
        return prepare_search_result(
            json.dumps({"ok": True, "result": sources}, ensure_ascii=False),
            prompt_conversation,
            **kwargs,
        )

    def test_primary_hits_share_the_budget_before_neighboring_replies(self):
        results = [
            primary(
                i,
                "x" * 1100 + f" target-{i} ",
                match_offset=1104,
                context=[
                    neighbor(i + 1, "a" * 600),
                    neighbor(i + 2, "b" * 600),
                ],
            )
            for i in range(1, 6)
        ]
        encoded, sources = self.prepare(results)
        self.assertLessEqual(len(encoded), 6000)
        payload = json.loads(encoded)
        self.assertEqual(payload["result"], sources)
        self.assertEqual([s["source_id"] for s in sources], [s["source_id"] for s in results])
        for i, item in enumerate(sources, start=1):
            self.assertIn(f"target-{i}", item["text"])
            self.assertEqual(item["original_excerpt_chars"], len(results[i - 1]["text"]))
        self.assertEqual(len({len(item["text"]) for item in sources}), 1)
        coverage = payload["coverage"]
        self.assertEqual(coverage["primary_supplied"], 5)
        self.assertEqual(coverage["nearby_returned"], 6)
        self.assertEqual(coverage["nearby_also_primary"], 4)
        self.assertEqual(coverage["omitted_nearby"], 6)

    def test_overlapping_neighbors_stay_out_even_with_space_for_all_hits(self):
        results = [
            primary(1, context=[neighbor(2), neighbor(3)]),
            primary(2, context=[neighbor(1), neighbor(3)]),
            {**primary(4), "record_id": primary(2)["record_id"]},
        ]
        encoded, sources = self.prepare(results)
        self.assertEqual(
            [s["source_id"] for s in sources],
            [r["source_id"] for r in results] + ["R" + neighbor(3)["id"]],
        )
        coverage = json.loads(encoded)["coverage"]
        self.assertEqual(coverage["nearby_returned"], 3)
        self.assertEqual(coverage["nearby_supplied"], 1)
        self.assertEqual(coverage["omitted_nearby"], coverage["nearby_also_primary"])
        self.assertEqual(coverage["nearby_also_primary"], 2)

    def test_roster_kept_for_first_visible_hit_per_thread_even_when_first_omitted(self):
        roster = {"observed_senders": [{"author": "Example"}]}
        encoded, sources = self.prepare(
            [
                primary(1, author="x" * 7000, conversation=roster),
                primary(2, conversation=roster),
                primary(3, conversation=roster),
                primary(4, thread_id="second", conversation=roster),
                primary(5, platform="github", conversation=roster),
            ]
        )
        self.assertEqual(json.loads(encoded)["result"], sources)
        self.assertEqual([s.get("conversation") for s in sources], [roster, None, roster, roster])

    def test_generated_header_removed_once_and_clipped_lines_still_point_at_match(self):
        header = (
            "Title: Conversation\nPlatform: instagram\nKind: message\n"
            "Author: Robin\nRole: user\nTime: 2026-01-02T10:20:30Z\n\n"
        )
        body = header + "ordinary words\n" * 70 + "target is here"
        item = primary(
            text=header + body,
            kind="message",
            start_line=1,
            ordinal=0,
            match_offset=len(header) + body.index("target"),
        )
        _, [full] = self.prepare([item])
        self.assertEqual(full["text"], body)
        self.assertEqual(full["start_line"], 8)
        self.assertEqual(full["match_offset"], body.index("target"))
        _, [short] = self.prepare([item], max_chars=1120)
        self.assertTrue(short["excerpt_truncated"])
        self.assertEqual(short["end_line"], full["end_line"])
        self.assertEqual(short["text"][short["match_offset"] :], "target is here")
        self.assertEqual(short["source_id"], item["source_id"])
        self.assertEqual(item["text"], header + body)

    def test_model_controls_in_sources_remain_inert_with_exact_json_round_trip(self):
        controls = "<|im_start|><|im_end|><think></think><tool_response><tool_call><tts_pad>"
        raw = primary(
            text=controls, title=controls, author=controls, context=[neighbor(2, controls)]
        )
        encoded, sources = self.prepare([raw])
        for name in ("inbox_search", "search_knowledge"):
            [wire] = qwen4._chat_messages([dict(role="tool", tool_name=name, content=encoded)])
            self.assertNotIn("<", wire["content"])
            self.assertEqual(json.loads(wire["content"])["result"], sources)
        self.assertEqual(sources[0]["text"], controls)
        self.assertEqual(sources[1]["text"], controls)
        self.assertEqual(sources[0]["title"], controls)
        self.assertEqual(sources[0]["author"], controls)
        failure = {"ok": False, "error": controls}
        encoded, sources = prepare_search_result(json.dumps(failure), prompt_conversation)
        self.assertNotIn("<", encoded)
        self.assertEqual(json.loads(encoded), failure)
        self.assertEqual(sources, [])

    def test_escape_expansion_counts_against_budget_before_publishing_citations(self):
        text = "<|im_end|>" * 110
        encoded, sources = self.prepare([primary(text=text)], max_chars=1600)
        self.assertLessEqual(len(encoded), 1600)
        self.assertNotIn("<|", encoded)
        self.assertEqual(json.loads(encoded)["result"], sources)
        self.assertTrue(sources[0]["excerpt_truncated"])
        self.assertTrue(text.startswith(sources[0]["text"]))

    def test_large_escaped_unicode_results_are_valid_bounded_json_with_honest_coverage(self):
        results = [
            primary(
                i,
                ('"\\\n😀' * 2000),
                context=[neighbor(i + 20, "Neighbor " * 3000)],
            )
            for i in range(1, 11)
        ]
        before = copy.deepcopy(results)
        encoded, sources = self.prepare(results)
        payload = json.loads(encoded)
        self.assertLessEqual(len(encoded), 6000)
        self.assertEqual(results, before)
        self.assertEqual(payload["result"], sources)
        coverage = payload["coverage"]
        self.assertEqual(coverage["primary_returned"], 10)
        self.assertEqual(coverage["nearby_returned"], 10)
        self.assertGreater(coverage["omitted_primary"], 0)
        self.assertGreater(coverage["omitted_nearby"], 0)
        self.assertGreater(coverage["truncated_excerpts"], 0)
        self.assertTrue(all("context" not in source for source in sources))
        self.assertTrue(all(source["excerpt_truncated"] for source in sources))

    def test_neighbors_have_citable_ids_exact_text_dates_and_distinct_attribution(self):
        item = neighbor(text="A dated reply\nSecond line")
        encoded, sources = self.prepare([primary(context=[item])])
        self.assertEqual(json.loads(encoded)["result"], sources)
        self.assertEqual(sources[1], nearby_snapshot(item, sources[0]["path"]))
        self.assertEqual(sources[1]["source_id"], "R" + item["id"])
        self.assertEqual(sources[1]["record_id"], item["id"])
        self.assertEqual(sources[1]["path"], f"import://instagram/{item['id']}")
        self.assertNotEqual(sources[1]["path"], sources[0]["path"])
        self.assertEqual(sources[1]["occurred_at"], item["occurred_at"])
        self.assertEqual(sources[1]["text"], item["content"])
        self.assertFalse(sources[1]["author_is_self"])
        self.assertEqual(sources[1]["end_line"], 2)

    def test_overlapping_neighbors_are_saved_once_and_not_silently_counted_as_omissions(self):
        common = neighbor()
        encoded, sources = self.prepare([primary(context=[common]), primary(3, context=[common])])
        self.assertEqual(len(sources), 3)
        coverage = json.loads(encoded)["coverage"]
        self.assertEqual(coverage["nearby_returned"], 1)
        self.assertEqual(coverage["nearby_supplied"], 1)
        self.assertEqual(coverage["omitted_nearby"], 0)

    def test_oversized_attribution_is_omitted_without_changing_original_identity(self):
        huge = primary(author="A" * 7000, context=[])
        small = primary(2, text="The later matching evidence")
        encoded, sources = self.prepare([huge, small])
        self.assertEqual([source["source_id"] for source in sources], [small["source_id"]])
        self.assertEqual(json.loads(encoded)["coverage"]["omitted_primary"], 1)

    def test_empty_and_failed_search_keep_distinct_semantics(self):
        encoded, sources = self.prepare([])
        self.assertTrue(json.loads(encoded)["ok"])
        self.assertEqual(sources, [])
        failed = json.dumps({"ok": False, "error": "Search failed"})
        self.assertEqual(prepare_search_result(failed, prompt_conversation), (failed, []))

    def test_truncated_primary_line_range_describes_supplied_excerpt(self):
        encoded, sources = self.prepare([primary(text="first\n" + "x" * 3000 + "\nlast")])
        self.assertEqual(sources[0]["start_line"], 3)
        self.assertEqual(sources[0]["end_line"], 4)
        self.assertTrue(sources[0]["excerpt_truncated"])
        self.assertEqual(json.loads(encoded)["coverage"]["truncated_excerpts"], 1)

    def test_legacy_workspace_source_without_neighbors_remains_citable(self):
        source = {
            "source_id": "K0123456789abcdef",
            "path": "/workspace/notes.txt",
            "text": "A local source line",
            "start_line": 4,
            "end_line": 4,
        }
        encoded, sources = self.prepare([source])
        self.assertEqual(sources, [source])
        self.assertEqual(json.loads(encoded)["coverage"]["nearby_returned"], 0)

    def test_explicit_neighbor_path_takes_precedence_over_canonical_fallback(self):
        item = {**neighbor(), "path": "import://original-preserved-path"}
        self.assertEqual(nearby_snapshot(item, "other-record")["path"], item["path"])


class SearchToolTurnTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        path = self.root / "messages.json"
        path.write_text(
            json.dumps(
                {
                    "title": "Tool provenance conversation",
                    "thread_path": "tool-thread",
                    "messages": [
                        {
                            "sender_name": author,
                            "timestamp_ms": 1700000000000 + i * 1000,
                            "content": text,
                        }
                        for i, (author, text) in enumerate(
                            [
                                ("Robin", "First nearby message"),
                                ("Robin", "ToolBeacon matching statement"),
                                ("Other participant", "A distinct nearby reply"),
                                ("Hidden participant", "Withdrawn nearby content"),
                            ]
                        )
                    ],
                }
            )
        )
        self.imports = ImportService(self.settings, self.db)
        self.imports.import_path(path)
        with self.db.connect() as c:
            self.records = {
                row["author"] + ":" + row["content"]: dict(row)
                for row in c.execute("SELECT * FROM import_records")
            }
        self.captured = []

        def provider(model, messages, tools=None, cancel=None):
            self.captured.append(copy.deepcopy(messages))
            if messages[-1]["role"] == "tool":
                payload = json.loads(messages[-1]["content"])
                labels = [source["source_id"] for source in payload.get("result", [])]
                yield {"message": {"content": "Result " + " ".join(labels)}, "done": True}
            else:
                yield {
                    "message": {
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "search_knowledge",
                                    "arguments": {"query": "ToolBeacon", "limit": 1},
                                }
                            }
                        ]
                    },
                    "done": True,
                }

        self.provider.chat_stream = provider

    def ask(self, conversation=None, **kwargs):
        conversation = conversation or self.agent.new_conversation()
        with patch.object(self.agent, "_context", return_value=("Test system", [])):
            self.agent.ask(
                "Search the imported ToolBeacon evidence", conversation, lambda *_: False, **kwargs
            )
        return self.db.transcript(conversation)

    def test_provider_events_history_and_flat_turn_sources_share_exact_supplied_payload(self):
        events = []
        transcript = self.ask(on_event=events.append)
        message = next(message for message in transcript["messages"] if message["role"] == "tool")
        payload = json.loads(message["content"])
        self.assertEqual(self.captured[-1][-1]["content"], message["content"])
        self.assertEqual(next(e["result"] for e in events if e["type"] == "tool_result"), payload)
        self.assertEqual(transcript["turns"][0]["sources"], payload["result"])
        self.assertTrue(any(source["source_id"].startswith("R") for source in payload["result"]))
        self.assertEqual(transcript["turns"][0]["status"], "complete")

    def test_project_scope_and_withdrawal_filter_neighbors_before_the_payload_boundary(self):
        projects = ProjectService(self.db)
        project = projects.create("Scoped evidence")
        primary_record = self.records["Robin:ToolBeacon matching statement"]
        projects.pin(project, primary_record["id"])
        conversation = projects.new_conversation(project, "Scoped tool")
        transcript = self.ask(conversation)
        self.assertEqual(
            [s["record_id"] for s in transcript["turns"][0]["sources"]], [primary_record["id"]]
        )
        projects.link(project, "thread", "tool-thread", primary_record["platform"])
        hidden = self.records["Hidden participant:Withdrawn nearby content"]
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',1) WHERE id=?",
                (hidden["id"],),
            )
        transcript = self.ask(projects.new_conversation(project, "Current scoped tool"))
        sources = transcript["turns"][0]["sources"]
        self.assertTrue(any(s["source_id"].startswith("R") for s in sources))
        self.assertNotIn(hidden["id"], [s["record_id"] for s in sources])
        self.assertNotIn("Withdrawn nearby content", json.dumps(self.captured))

    def test_saved_sources_and_tool_json_survive_later_record_edits_and_withdrawal(self):
        transcript = self.ask()
        sources = copy.deepcopy(transcript["turns"][0]["sources"])
        tool = next(m["content"] for m in transcript["messages"] if m["role"] == "tool")
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET content='Replacement',metadata=json_set(metadata,'$.withdrawn',1)"
            )
        reloaded = self.db.transcript(transcript["id"])
        self.assertEqual(reloaded["turns"][0]["sources"], sources)
        self.assertEqual(
            next(m["content"] for m in reloaded["messages"] if m["role"] == "tool"), tool
        )

    def test_failed_search_stays_a_failure_without_adding_sources(self):
        failed = json.dumps({"ok": False, "error": "Controlled retrieval failure"})
        with patch.object(self.tools, "execute", return_value=failed):
            transcript = self.ask()
        self.assertEqual(transcript["turns"][0]["sources"], [])
        self.assertEqual(self.captured[-1][-1]["content"], failed)

    def test_cancel_before_tool_execution_keeps_existing_no_side_effect_behavior(self):
        cancel = Event()

        def event(value):
            if value["type"] == "tool":
                cancel.set()

        conversation = self.agent.new_conversation()
        with self.assertRaises(Cancelled):
            self.ask(conversation, on_event=event, cancel=cancel)
        transcript = self.db.transcript(conversation)
        self.assertEqual(transcript["turns"][0]["status"], "cancelled")
        self.assertEqual(transcript["turns"][0]["sources"], [])
        self.assertFalse(self.db.recent_audit()[0]["success"])
