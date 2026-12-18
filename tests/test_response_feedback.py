import test_release


class ResponseFeedbackTests(test_release.Fixture):
    def test_changes_preserve_metadata_and_do_not_enter_the_model_context(self):
        chat = self.db.create_conversation("Fixture")
        turn = self.db.start_turn(chat, {}, [])
        stats = {"generated_tokens": 7, "tokens_per_second": 3.5}
        self.db.add_message(chat, "user", "A question", turn_id=turn)
        self.db.add_message(chat, "assistant", "An answer", {"generation_stats": stats}, turn)
        self.db.finish_turn(turn, "complete")
        message = self.db.transcript(chat)["messages"][-1]["id"]

        for rating in ("good", "bad", None):
            saved = self.db.rate_response(message, rating)
            self.assertEqual(saved, {"message_id": message, "rating": rating})
            metadata = self.db.transcript_page(chat)["messages"][-1]["metadata"]
            self.assertEqual(
                metadata, {"generation_stats": stats, **({"rating": rating} if rating else {})}
            )
            self.assertNotIn("rating", self.db.context_history(chat, 10, 5000)[-1])

    def test_ineligible_messages_and_invalid_inputs_are_rejected(self):
        chat = self.db.create_conversation("Fixture")
        turn = self.db.start_turn(chat, {}, [])
        for role, content, metadata in [
            ("user", "Hello", {}),
            ("assistant", "", {}),
            ("assistant", "The file tool is running", {"tool_calls": [{"function": {}}]}),
            ("assistant", "Partial output", {"partial": True}),
            ("tool", "A tool observation", {}),
        ]:
            self.db.add_message(chat, role, content, metadata, turn)
        self.db.finish_turn(turn, "complete")
        pending = self.db.start_turn(chat, {}, [])
        self.db.add_message(chat, "assistant", "Unfinished", turn_id=pending)
        before = self.db.transcript(chat)["messages"]
        for message in before:
            with self.subTest(message=message["id"]), self.assertRaises(ValueError):
                self.db.rate_response(message["id"], "good")
        for key, rating in [(True, "bad"), (2**64, "good"), (1, "other"), (1, {})]:
            with self.assertRaises(ValueError):
                self.db.rate_response(key, rating)
        self.assertEqual(before, self.db.transcript(chat)["messages"])
        self.db.finish_turn(pending, "cancelled")
        with self.assertRaises(ValueError):
            self.db.rate_response(before[-1]["id"], "good")
