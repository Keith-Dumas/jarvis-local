"""Unresolved short continuations get a bounded application reply, without inference."""

from __future__ import annotations

import io
import threading
from contextlib import ExitStack, contextmanager, redirect_stdout
from unittest.mock import patch

import test_release

from jarvis.cli import stream_notice
from jarvis.followup import CLARIFICATION, USER_WINDOW
from jarvis.model_tiers import TIERS
from jarvis.projects import ProjectService
from jarvis.streaming import Cancelled
from jarvis.web import WebApp


class ContinuationClarificationTests(test_release.Fixture):
    @contextmanager
    def no_inference(self):
        with ExitStack() as stack:
            for target, name in (
                (self.provider, "models"),
                (self.provider, "embed"),
                (self.provider, "chat_stream"),
                (self.retriever, "search"),
                (self.tools, "execute"),
                (self.agent, "_context"),
            ):
                stack.enter_context(patch.object(target, name, side_effect=AssertionError(name)))
            stack.enter_context(
                patch("jarvis.routing.available_memory_gib", side_effect=AssertionError("RAM"))
            )
            yield

    def ask(self, prompt="continue", cid=None, **kwargs):
        cid = cid or self.agent.new_conversation()
        return self.agent.ask(prompt, cid, lambda *_: False, **kwargs), self.db.transcript(cid)

    def user_turn(self, cid, prompt, status="complete"):
        turn = self.db.start_turn(cid, {}, [])
        self.db.add_message(cid, "user", prompt, turn_id=turn)
        self.db.finish_turn(turn, status)
        return turn

    def test_new_conversation_clarifies_offline_even_with_heavy_selected(self):
        with self.no_inference():
            answer, transcript = self.ask(model=TIERS["heavy"]["model"])
        self.assertEqual(answer, CLARIFICATION)
        turn = transcript["turns"][-1]
        self.assertEqual(turn["route"]["response_mode"], "continuation_clarification")
        self.assertIsNone(turn["route"]["model"])
        self.assertEqual(turn["route"]["requested"], TIERS["heavy"]["model"])
        self.assertEqual(turn["route"]["retrieval"]["query"], "")
        self.assertEqual(turn["sources"], [])
        self.assertEqual(turn["status"], "complete")

    def test_normal_events_cli_and_full_transcript_keep_exact_application_reply(self):
        events = []
        with self.no_inference():
            answer, transcript = self.ask("WHAT’S NEXT?!", on_event=events.append)
        self.assertEqual([e["type"] for e in events], ["route", "sources", "turn", "delta"])
        self.assertEqual(events[1]["sources"], [])
        self.assertEqual(events[2]["id"], transcript["turns"][0]["id"])
        self.assertEqual(events[3]["text"], answer)
        self.assertEqual([m["role"] for m in transcript["messages"]], ["user", "assistant"])
        self.assertEqual(transcript["messages"][0]["content"], "WHAT’S NEXT?!")
        self.assertEqual(transcript["messages"][1]["content"], CLARIFICATION)
        self.assertTrue(
            all(m["turn_id"] == transcript["turns"][0]["id"] for m in transcript["messages"])
        )
        output = io.StringIO()
        with redirect_stdout(output):
            for event in events:
                stream_notice(event)
        self.assertIn("[clarification] Topic needed", output.getvalue())
        self.assertIn(CLARIFICATION, output.getvalue())
        self.assertNotIn("[model]", output.getvalue())

    def test_repeated_clarifications_never_create_their_own_topic(self):
        cid = self.agent.new_conversation()
        with self.no_inference():
            for prompt in ("continue", "please continue", "more", "what next?"):
                answer, transcript = self.ask(prompt, cid)
                self.assertEqual(answer, CLARIFICATION)
        self.assertEqual(len(transcript["turns"]), 4)
        self.assertTrue(all(t["sources"] == [] for t in transcript["turns"]))

    def test_latest_failed_or_legacy_topic_blocks_older_completed_topic(self):
        for status in ("cancelled", "error", "running", "legacy"):
            with self.subTest(status=status):
                cid = self.agent.new_conversation()
                self.user_turn(cid, "OLD_TOPIC_9382")
                if status == "legacy":
                    self.db.add_message(cid, "user", "UNFINISHED_TOPIC_7291")
                else:
                    self.user_turn(cid, "UNFINISHED_TOPIC_7291", status)
                before = self.db.transcript(cid)
                with self.no_inference():
                    answer, transcript = self.ask(cid=cid)
                self.assertEqual(answer, CLARIFICATION)
                self.assertEqual(transcript["turns"][:-1], before["turns"])
                self.assertEqual(transcript["messages"][:-2], before["messages"])

    def test_completed_topic_outside_user_window_clarifies_without_older_history(self):
        cid = self.agent.new_conversation()
        self.user_turn(cid, "PRIVATE_OLDER_TOPIC_4823")
        for _ in range(USER_WINDOW):
            self.user_turn(cid, "continue")
        with self.no_inference():
            answer, transcript = self.ask(cid=cid)
        self.assertEqual(answer, CLARIFICATION)
        self.assertNotIn("PRIVATE_OLDER_TOPIC_4823", answer)
        self.assertEqual(transcript["turns"][-1]["sources"], [])

    def test_profiles_assistant_tool_and_another_chat_do_not_supply_a_topic(self):
        other = self.agent.new_conversation()
        self.user_turn(other, "PRIVATE_OTHER_CHAT_3842")
        self.db.upsert_memory("profile.name", "PRIVATE_MEMORY_2384", "user")
        cid = self.agent.new_conversation()
        self.db.add_message(cid, "assistant", "PRIVATE_ASSISTANT_8451")
        self.db.add_message(cid, "tool", "PRIVATE_TOOL_8421")
        with self.no_inference():
            answer, transcript = self.ask(cid=cid)
        self.assertEqual(answer, CLARIFICATION)
        self.assertEqual(transcript["turns"][-1]["sources"], [])

    def test_project_selection_does_not_invent_a_continuation_topic(self):
        projects = ProjectService(self.db)
        project = projects.create("PRIVATE_PROJECT_9482")
        projects.item(project, "next_step", "PRIVATE_PROJECT_NOTE_1842")
        cid = projects.new_conversation(project, "Project chat")
        with self.no_inference():
            answer, transcript = self.ask(cid=cid)
        self.assertEqual(answer, CLARIFICATION)
        self.assertEqual(transcript["turns"][-1]["sources"], [])
        self.assertEqual(projects.for_conversation(cid)["id"], project)

    def test_cancel_before_publication_creates_no_turn_or_messages(self):
        cid = self.agent.new_conversation()
        cancel = threading.Event()
        cancel.set()
        with self.no_inference(), self.assertRaises(Cancelled):
            self.ask(cid=cid, cancel=cancel)
        self.assertEqual(self.db.transcript(cid)["turns"], [])
        self.assertEqual(self.db.transcript(cid)["messages"], [])

    def test_stop_during_route_or_delta_keeps_cancelled_status_and_partial_only_if_delivered(self):
        for event_type in ("route", "delta"):
            with self.subTest(event_type=event_type):
                cid, cancel = self.agent.new_conversation(), threading.Event()

                def emit(event):
                    if event["type"] == event_type:
                        cancel.set()

                with self.no_inference(), self.assertRaises(Cancelled):
                    self.ask(cid=cid, cancel=cancel, on_event=emit)
                transcript = self.db.transcript(cid)
                self.assertEqual(transcript["turns"][0]["status"], "cancelled")
                self.assertEqual(transcript["messages"][0]["role"], "user")
                if event_type == "route":
                    self.assertEqual(len(transcript["messages"]), 1)
                else:
                    self.assertEqual(len(transcript["messages"]), 2)
                    self.assertEqual(transcript["messages"][1]["content"], CLARIFICATION)
                    self.assertTrue(transcript["messages"][1]["metadata"]["partial"])

    def test_failed_delivery_marks_error_and_preserves_only_delivered_partial_answer(self):
        for event_type in ("sources", "delta"):
            with self.subTest(event_type=event_type):
                cid = self.agent.new_conversation()

                def emit(event):
                    if event["type"] == event_type:
                        raise RuntimeError("fixture stream failed")

                with self.no_inference(), self.assertRaisesRegex(RuntimeError, "fixture stream"):
                    self.ask(cid=cid, on_event=emit)
                transcript = self.db.transcript(cid)
                self.assertEqual(transcript["turns"][0]["status"], "error")
                self.assertEqual(transcript["turns"][0]["error"], "fixture stream failed")
                self.assertEqual(len(transcript["messages"]), 2 if event_type == "delta" else 1)

    def test_explicit_new_topic_after_clarification_uses_normal_inference(self):
        cid = self.agent.new_conversation()
        with self.no_inference():
            self.ask(cid=cid)
        answer, transcript = self.ask("Explain Cedar recovery", cid)
        self.assertEqual(len(self.provider.received), 1)
        self.assertNotEqual(answer, CLARIFICATION)
        self.assertEqual(transcript["turns"][-1]["route"]["retrieval"]["mode"], "prompt")

    def test_compound_or_extra_instructions_are_not_intercepted(self):
        for prompt in (
            "continue with Cedar recovery",
            "continue and list my files",
            "more details please",
        ):
            with self.subTest(prompt=prompt):
                _, transcript = self.ask(prompt)
                self.assertEqual(transcript["turns"][0]["route"]["retrieval"]["mode"], "prompt")
                self.assertNotIn("response_mode", transcript["turns"][0]["route"])

    def test_web_job_stream_completes_with_application_route_and_no_model(self):
        app = WebApp(self.agent, token="fixture-token")
        with self.no_inference():
            started = app.start("continue", None, model=TIERS["heavy"]["model"])
            job = app.jobs[started["id"]]
            job.attached.set()
            self.assertTrue(job.done.wait(5), "Application clarification did not finish")
        events = []
        while not job.events.empty():
            events.append(job.events.get_nowait())
        self.assertEqual([e["type"] for e in events], ["route", "sources", "turn", "delta", "done"])
        self.assertEqual(events[0]["response_mode"], "continuation_clarification")
        self.assertEqual(events[-1]["answer"], CLARIFICATION)
        self.assertIsNone(app.active)
        self.assertEqual(
            self.db.transcript(started["conversation_id"])["turns"][0]["status"], "complete"
        )
