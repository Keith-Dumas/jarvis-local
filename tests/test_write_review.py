"""Synthetic workspace changes, single-use approvals and model/receipt isolation."""

import json
import os
import threading
import unittest
from unittest.mock import patch

import test_release

from jarvis import write_review
from jarvis.approvals import ApprovalBroker, action_digest


class ReviewDescription(unittest.TestCase):
    def test_plain_lines_context_and_line_endings(self):
        old = b"first\nnext\r\nlast"
        review = write_review.describe(len(old), old, "first\nnext\nnew text\n")
        self.assertEqual((review["added"], review["removed"]), (2, 2))
        self.assertEqual(review["before"], len(old))
        self.assertEqual(review["after"], 20)
        self.assertEqual(
            [r["kind"] for r in review["rows"]], ["context", "delete", "delete", "add", "add"]
        )
        self.assertEqual(review["rows"][1]["ending"], "CRLF")
        self.assertEqual(review["rows"][2]["ending"], "No final newline")
        self.assertEqual(review["rows"][-1]["new"], 3)
        self.assertIsNone(review["rows"][-1]["old"])

    def test_line_numbers_gaps_and_multibyte_strings(self):
        old = "".join(f"row {i}\n" for i in range(25))
        new = old.replace("row 1\n", "☕\n").replace("row 19\n", "☃\n")
        result = write_review.describe(len(old), old.encode(), new)
        self.assertEqual(result["after"], len(new.encode()))
        self.assertEqual([r["old"] for r in result["rows"] if r["kind"] == "delete"], [2, 20])
        self.assertEqual(sum(r["kind"] == "gap" for r in result["rows"]), 1)
        self.assertNotIn("row 7", str(result))
        self.assertFalse(result["truncated"])

    def test_empty_identical_and_removal(self):
        self.assertTrue(write_review.describe(None, None, "")["create"])
        self.assertFalse(write_review.describe(0, b"", "")["create"])
        self.assertTrue(write_review.describe(0, b"", "")["unchanged"])
        result = write_review.describe(4, b"old\n", "")
        self.assertEqual((result["added"], result["removed"]), (0, 1))
        self.assertFalse(result["unchanged"])

    def test_unreadable_is_never_described_as_new_or_unchanged(self):
        for old, size, reason in [
            (None, write_review.MAX_BYTES + 1, "256 KiB"),
            (b"a\x00", 2, "binary"),
            (b"\xff", 1, "UTF-8"),
        ]:
            with self.subTest(reason=reason):
                review = write_review.describe(size, old, "new")
                self.assertIn(reason, review["notice"])
                self.assertFalse(review["create"] or review["unchanged"])
                self.assertIsNone(review["added"])
                self.assertIsNone(review["removed"])
                self.assertEqual(review["rows"][0]["kind"], "proposed")

    def test_compare_and_display_cost_is_bounded(self):
        for text in ["x" * 10_000, "\n" * 999_999, ("X" * 500 + "\n") * 110]:
            result = write_review.describe(None, None, text)
            self.assertTrue(result["truncated"])
            self.assertLessEqual(len(result["rows"]), write_review.MAX_ROWS)
            self.assertLessEqual(
                sum(len(row["text"]) for row in result["rows"]), write_review.MAX_CHARS
            )
            self.assertTrue(
                all(len(row["text"]) <= write_review.MAX_WIDTH for row in result["rows"])
            )
        with patch("jarvis.write_review.SequenceMatcher") as matcher:
            write_review.describe(1, b"a", "X" * (write_review.MAX_BYTES + 1))
            write_review.describe(1, b"a", "X\n" * write_review.MAX_LINES)
            matcher.assert_not_called()


class WriteApproval(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.file = self.workspace / "example.txt"
        self.args = dict(path=self.file.name, content="replacement text\n", overwrite=True)
        self.broker = ApprovalBroker(1)
        self.events = []

    def operation(self, callback=None, *, decision=True, name="write_file", args=None):
        def emit(event):
            self.events.append(event)
            if event["type"] == "approval":
                if callback:
                    callback(event)
                self.broker.resolve(event["id"], event["digest"], decision)

        return json.loads(
            self.tools.execute(
                name, self.args if args is None else args, self.broker.bind(emit, threading.Event())
            )
        )

    def test_contents_appear_only_in_browser_approval(self):
        previous = "private prior line"
        self.file.write_text(previous)
        result = self.operation()
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.file.read_text(), self.args["content"])
        self.assertEqual([e["type"] for e in self.events], ["approval", "approval_closed"])
        event = self.events[0]
        self.assertIn(previous, str(event["write_review"]))
        self.assertEqual(event["arguments"], self.args)
        self.assertNotEqual(event["digest"], action_digest("write_file", self.args))
        self.assertNotIn(previous, str(result))
        self.assertNotIn(previous, str(self.db.recent_audit()))
        self.assertNotIn(self.args["content"].strip(), str(self.db.recent_audit()))
        self.assertFalse(self.broker.pending)
        with self.assertRaises(ValueError):
            self.broker.resolve(event["id"], event["digest"], True)

    def test_approval_preview_is_not_returned_to_model_or_saved_in_transcript(self):
        previous = "private content from before the edit"
        self.file.write_text(previous)
        response = iter(
            [
                {"tool_calls": [{"function": {"name": "write_file", "arguments": self.args}}]},
                {"content": "All done."},
            ]
        )
        requests = []
        events = []

        def stream(model, messages, tools, cancel):
            requests.append(json.dumps(messages))
            yield {"message": next(response), "done": True}

        def decide(event):
            self.events.append(event)
            if event["type"] == "approval":
                self.broker.resolve(event["id"], event["digest"], True)

        cid = self.agent.new_conversation()
        with patch.object(self.provider, "chat_stream", side_effect=stream):
            result = self.agent.ask(
                "/build Update example.txt",
                cid,
                self.broker.bind(decide, threading.Event()),
                on_event=events.append,
            )
        self.assertEqual(self.file.read_text(), self.args["content"])
        self.assertIn(previous, str(self.events[0]["write_review"]))
        self.assertEqual(len(requests), 2)
        for target in [requests, events, result, self.db.recent_audit(), self.db.transcript(cid)]:
            self.assertNotIn(previous, str(target))
            self.assertNotIn("write_review", str(target))

    def test_wrong_digest_rejected_and_decline_preserves_original(self):
        self.file.write_text("before")
        wrong = []

        def changed(event):
            try:
                self.broker.resolve(event["id"], action_digest("write_file", self.args), True)
            except ValueError as exc:
                wrong.append(str(exc))

        result = self.operation(changed, decision=False)
        self.assertTrue(wrong)
        self.assertFalse(result["ok"])
        self.assertEqual(self.file.read_text(), "before")
        self.assertFalse(self.db.recent_audit()[0]["approved"])

    def test_live_changes_while_approval_waits(self):
        def replace():
            other = self.workspace / "other"
            other.write_text("before")
            other.replace(self.file)

        for change in (lambda: self.file.write_text("edited"), replace, self.file.unlink):
            self.file.write_text("before")
            result = self.operation(lambda _: change())
            self.assertFalse(result["ok"], result)
            self.assertIn("changed", result["error"])
            if self.file.exists():
                self.assertNotEqual(self.file.read_text(), self.args["content"])
            self.assertFalse(list(self.workspace.glob(".jarvis-write-*")))

    def test_check_again_before_replacing(self):
        self.file.write_text("before")
        real_fsync = os.fsync

        def fsync(fd):
            self.file.write_text("changed while saving")
            real_fsync(fd)

        with patch("jarvis.workspace.os.fsync", side_effect=fsync):
            result = self.operation()
        self.assertFalse(result["ok"])
        self.assertEqual(self.file.read_text(), "changed while saving")
        self.assertFalse(list(self.workspace.glob(".jarvis-write-*")))

    def test_missing_target_never_replaced_if_it_appears(self):
        result = self.operation(lambda _: self.file.write_text("appeared"))
        self.assertTrue(self.events[0]["write_review"]["create"])
        self.assertFalse(result["ok"])
        self.assertEqual(self.file.read_text(), "appeared")

    def test_new_file_and_changed_metadata_create_different_reviews(self):
        self.assertTrue(self.operation()["ok"])
        create = self.events[0]
        self.assertTrue(create["write_review"]["create"])
        self.assertEqual(create["write_review"]["added"], 1)
        self.assertFalse(self.operation(decision=False)["ok"])
        same = self.events[-2]
        self.assertTrue(same["write_review"]["unchanged"])
        self.assertNotEqual(same["digest"], create["digest"])
        self.file.rename(self.workspace / "previous")
        self.file.write_text(self.args["content"])
        self.assertFalse(self.operation(decision=False)["ok"])
        self.assertNotEqual(same["digest"], self.events[-2]["digest"])

    def test_read_only_and_nonregular_targets_never_reach_browser(self):
        outside = self.root / "outside"
        outside.write_text("outside content")
        self.file.symlink_to(outside)
        self.assertFalse(self.operation()["ok"])
        self.file.unlink()
        os.link(outside, self.file)
        self.assertFalse(self.operation()["ok"])
        self.file.unlink()
        os.mkfifo(self.file)
        self.assertFalse(self.operation()["ok"])
        self.file.unlink()
        self.tools.policy = "read-only"
        with patch.object(self.tools.files, "write_target") as capture:
            self.assertFalse(self.operation()["ok"])
            capture.assert_not_called()
        self.assertEqual(self.events, [])
        self.assertEqual(outside.read_text(), "outside content")

    def test_non_write_approvals_and_cli_signature_unchanged(self):
        args = {"key": "fact", "value": "synthetic"}
        result = self.operation(name="remember", args=args, decision=False)
        self.assertFalse(result["ok"])
        self.assertNotIn("write_review", self.events[0])
        self.assertEqual(self.events[0]["digest"], action_digest("remember", args))
        self.file.write_text("before")

        def cli(name, shown):
            self.assertEqual(name, "write_file")
            self.assertEqual(shown, self.args)
            return True

        with patch("jarvis.write_review.describe") as describe:
            result = json.loads(self.tools.execute("write_file", self.args, cli))
            self.assertTrue(result["ok"], result)
            describe.assert_not_called()

    def test_read_only_switch_while_reviewing_blocks_approval(self):
        self.file.write_text("before")
        result = self.operation(lambda _: setattr(self.tools, "policy", "read-only"))
        self.assertFalse(result["ok"])
        self.assertEqual(self.file.read_text(), "before")

    def test_missing_parent_after_preview_is_not_recreated(self):
        folder = self.workspace / "folder"
        folder.mkdir()
        self.file = folder / self.file.name
        self.file.write_text("before")
        self.args["path"] = "folder/" + self.file.name
        result = self.operation(lambda _: folder.rename(self.workspace / "renamed"))
        self.assertFalse(result["ok"])
        self.assertFalse(folder.exists())
        self.assertEqual((self.workspace / "renamed" / self.file.name).read_text(), "before")


if __name__ == "__main__":
    unittest.main()
