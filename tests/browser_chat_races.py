"""Real clicks against a disposable loopback JARVIS, with controlled response order."""

import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import test_release
from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright


class ChatTransitions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        root = stack.enter_context(tempfile.TemporaryDirectory())
        pw = stack.enter_context(sync_playwright())
        cls.browser = stack.enter_context(pw.chromium.launch())
        stack.enter_context(
            patch.dict(os.environ, HOME=root, JARVIS_QWEN4_HOME=str(Path(root) / "qwen"))
        )
        for service in (
            "BackgroundJobs",
            "protection.Protection",
            "learning_web.LearningJobs",
            "InboxWatcher",
        ):
            stack.enter_context(patch(f"jarvis.web.{service}.start"))

    def setUp(self):
        f = self.fixture = test_release.WebTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.addCleanup(f.tearDown)
        self.alpha = f.db.create_conversation("Alpha")
        self.beta = f.db.create_conversation("Beta")
        for ident in (self.alpha, self.beta):
            f.db.add_message(ident, "user", "Earlier question")

    def launch(self, *, mobile=False, hold=None):
        f = self.fixture
        viewport = dict(width=390, height=844) if mobile else dict(width=1440, height=900)
        p = self.page = self.browser.new_page(viewport=viewport, reduced_motion="reduce")
        self.addCleanup(p.close)
        errors = []
        self.addCleanup(self.assertEqual, errors, [])
        p.on("pageerror", lambda error: errors.append(str(error)))
        p.set_default_timeout(5000)
        self.pending, self.posts = [], []

        def guard(route):
            request = route.request
            if not request.url.startswith(f.server.origin + "/"):
                errors.append("Unexpected outbound request")
                return route.abort()
            path = urlsplit(request.url).path
            if path == "/api/chat" and request.method == "POST":
                self.posts.append(request.post_data_json)
                return route.fulfill(status=503, json={"error": "Test model unavailable"})
            if path == hold:
                self.pending.append(route)
                return
            route.continue_()

        p.route("**/*", guard)
        p.goto(f.server.origin + "/#token=" + f.app.token)
        p.locator("#home-open-chat").click()
        self.rows = p.locator("#conversation-items button")
        expect(self.rows).to_have_count(2)
        self.fresh = p.get_by_role("button", name="New chat", exact=True)
        return p

    def open_alpha(self):
        if not self.page.locator("#sidebar").is_visible():
            self.page.locator("#menu").click()
        self.rows.filter(has_text="Alpha").click()

    def test_reopen_menu_during_mobile_chat_load(self):
        p = self.launch(mobile=True, hold=f"/api/conversations/{self.alpha}")
        with p.expect_request(f"**/api/conversations/{self.alpha}?*"):
            self.open_alpha()
        menu = p.locator("#menu")
        menu.click()
        expect(p.locator("#sidebar")).to_be_visible()
        self.pending.pop().continue_()
        expect(p.locator("#title")).to_have_text("Alpha")
        expect(p.locator("#sidebar")).to_be_visible()
        expect(menu).to_have_attribute("aria-expanded", "true")
        p.keyboard.press("Escape")
        expect(p.locator("#sidebar")).to_be_hidden()
        expect(menu).to_have_attribute("aria-expanded", "false")
        expect(p.locator(".workspace-shell")).not_to_have_attribute("inert", "")
        self.fresh.click()
        expect(p.locator("#prompt")).to_be_focused()
        expect(p.locator("#title")).to_have_text("New conversation")

    def test_mobile_view_all_after_filter(self):
        self.view_all_after_filter(mobile=True)

    def test_desktop_view_all_after_filter(self):
        self.view_all_after_filter(mobile=False)

    def test_clear_search_and_start_fresh_show_all_saved_chats(self):
        p = self.launch()
        query = p.locator("#conversation-query")
        query.fill("Beta")
        query.press("Enter")
        expect(self.rows).to_have_text(["Beta"])
        query.clear()
        expect(self.rows).to_have_text(["Beta", "Alpha"])
        expect(query).to_be_focused()
        query.fill("Alpha")
        query.press("Enter")
        expect(self.rows).to_have_text(["Alpha"])
        self.open_alpha()
        expect(p.locator("#title")).to_have_text("Alpha")
        self.fresh.click()
        expect(query).to_have_value("")
        expect(self.rows).to_have_text(["Beta", "Alpha"])
        expect(p.locator("#prompt")).to_be_focused()
        self.assertEqual(self.posts, [])

    def test_saved_reply_does_not_replace_unsent_first_message(self):
        p = self.launch()
        editor = p.locator("#prompt")
        editor.fill("Unsent first message")
        self.open_alpha()
        expect(p.locator("#title")).to_have_text("Alpha")
        expect(editor).to_have_value("")
        editor.fill("Unsent Alpha reply")
        self.fresh.click()
        restore = p.get_by_role("button", name="Restore draft")
        restore.click()
        expect(p.locator("#title")).to_have_text("Alpha")
        expect(editor).to_have_value("Unsent Alpha reply")
        editor.clear()
        self.fresh.click()
        expect(editor).to_have_value("")
        restore.click()
        expect(p.locator("#title")).to_have_text("New conversation")
        expect(editor).to_have_value("Unsent first message")
        expect(p.locator("#messages .message")).to_have_count(0)
        editor.clear()
        expect(restore).to_have_count(0)
        self.assertNotIn("Unsent", p.evaluate("JSON.stringify([localStorage,sessionStorage])"))
        self.assertEqual(self.posts, [])

    def test_no_model_opens_recommendations_and_keeps_draft(self):
        self.fixture.provider.models = lambda: []
        memory = {"state": "observed", "total_gib": 8, "available_gib": 6}
        gpu = {"state": "unavailable", "devices": []}
        self.enterContext(patch("jarvis.model_controls.memory_snapshot", return_value=memory))
        self.enterContext(patch("jarvis.model_controls.gpu_snapshot", return_value=gpu))
        p = self.launch()
        editor = p.locator("#prompt")
        editor.fill("First question")
        setup = p.locator("#chat-view .chat-setup")
        setup.get_by_role("button", name="Recommend a model").click()
        expect(p.locator("#model-advisor")).to_be_in_viewport()
        expect(p.locator("#advisor-model")).to_contain_text("Qwen3.5 4B")
        expect(p.locator("#advisor-goal")).to_be_focused()
        expect(p.locator("#advisor-use")).to_be_disabled()
        open_workspace(p, "chat")
        expect(editor).to_have_value("First question")
        self.fixture.provider.models = lambda: ["qwen3.5:4b"]
        setup.get_by_role("button", name="Check again").click()
        expect(setup).to_be_hidden()
        expect(editor).to_have_value("First question")
        expect(editor).to_be_focused()
        self.assertEqual(self.posts, [])

    def view_all_after_filter(self, *, mobile):
        p = self.launch(mobile=mobile)
        if mobile:
            p.locator("#menu").click()
        query = p.locator("#conversation-query")
        query.fill("Beta")
        query.press("Enter")
        expect(self.rows).to_have_text(["Beta"])
        open_workspace(p, "home")
        p.get_by_role("button", name="View all conversations").click()
        expect(p.locator("#sidebar")).to_be_visible()
        expect(query).to_have_value("")
        expect(self.rows).to_have_count(2)
        self.rows.filter(has_text="Alpha").click()
        expect(p.locator("#title")).to_have_text("Alpha")
        expect(p.locator("#messages")).to_contain_text("Earlier question")

    def test_library_search_keeps_attached_evidence(self):
        db = self.fixture.db
        attached = {
            "source_id": "attached",
            "title": "Original citation",
            "path": "citation.txt",
            "text": "Already attached to Alpha",
            "start_line": 1,
            "end_line": 2,
        }
        turn = db.start_turn(self.alpha, {}, [attached])
        db.add_message(self.alpha, "user", "Earlier Alpha query", turn_id=turn)
        db.add_message(self.alpha, "assistant", "Earlier answer", turn_id=turn)
        db.finish_turn(turn, "complete")
        p = self.launch(hold="/api/search")
        self.open_alpha()
        expect(p.locator("#title")).to_have_text("Alpha")
        p.get_by_role("button", name="Conversation sources").click()
        evidence = p.locator("#turn-sources")
        expect(evidence).to_contain_text("Original citation")
        evidence.get_by_text("View source text").click()
        expect(evidence.locator("pre")).to_be_visible()
        query = p.locator("#search-query")
        query.fill("Separate lookup")
        with p.expect_request("**/api/search?*"):
            query.press("Enter")
        result = dict(attached, source_id="lookup", title="Separate match", text="Separate text")
        self.pending.pop().fulfill(json=[result])
        matches = p.locator("#source-matches")
        expect(matches).to_contain_text("Separate match")
        expect(matches).not_to_contain_text("Original citation")
        expect(evidence).not_to_contain_text("Separate match")
        expect(evidence.locator("pre")).to_be_visible()
        expect(evidence.locator("pre")).to_have_text("Already attached to Alpha")
        query.clear()
        expect(matches).to_be_empty()
        expect(evidence.locator("pre")).to_be_visible()

    def test_late_source_search_after_new_chat(self):
        p = self.launch(hold="/api/search")
        self.open_alpha()
        expect(p.locator("#title")).to_have_text("Alpha")
        sources = p.get_by_role("button", name="Conversation sources")
        sources.click()
        query = p.locator("#search-query")
        query.fill("Alpha private search")
        with p.expect_request("**/api/search?*"):
            query.press("Enter")
        p.locator("#context-close").click()
        self.fresh.click()
        expect(p.locator("#title")).to_have_text("New conversation")
        hit = {
            "source_id": "s1",
            "title": "Alpha document",
            "path": "alpha.txt",
            "text": "Alpha private source",
            "start_line": 1,
            "end_line": 2,
        }
        with p.expect_event("requestfinished", predicate=lambda r: "/api/search?" in r.url):
            self.pending.pop().fulfill(json=[hit])
        sources.click()
        expect(query).to_be_visible()
        expect(p.locator("#turn-sources")).to_be_empty()
        expect(p.locator("#source-matches")).to_be_empty()
        expect(query).to_have_value("")

    def test_new_chat_wins_over_slow_saved_chat(self):
        p = self.launch(hold=f"/api/conversations/{self.alpha}")
        editor = p.locator("#prompt")
        self.rows.filter(has_text="Beta").click()
        expect(p.locator("#title")).to_have_text("Beta")
        editor.fill("Beta only")
        with p.expect_request(f"**/api/conversations/{self.alpha}?*"):
            self.open_alpha()
        expect(p.locator("#send")).to_be_disabled()
        self.fresh.click()
        expect(editor).to_have_value("")
        editor.fill("My next question")
        with p.expect_event("requestfinished", predicate=lambda r: f"/{self.alpha}?" in r.url):
            self.pending.pop().continue_()
        editor.press("Enter")
        expect(p.locator("#notice")).to_contain_text("Test model unavailable")
        self.assertEqual(len(self.posts), 1)
        self.assertIsNone(self.posts[0]["conversation_id"])
        self.assertEqual(self.posts[0]["prompt"], "My next question")
        expect(p.locator("#title")).to_have_text("New conversation")
        expect(editor).to_have_value("My next question")
        editor.clear()
        p.get_by_role("button", name="Restore draft").click()
        expect(p.locator("#title")).to_have_text("Beta")
        expect(editor).to_have_value("Beta only")

    def test_error_opening_chat_keeps_active_draft(self):
        p = self.launch(hold=f"/api/conversations/{self.alpha}")
        editor = p.locator("#prompt")
        self.rows.filter(has_text="Beta").click()
        expect(p.locator("#title")).to_have_text("Beta")
        editor.fill("Draft in progress")
        with p.expect_request(f"**/api/conversations/{self.alpha}?*"):
            self.open_alpha()
        editor.fill("Edited while waiting")
        self.pending.pop().fulfill(status=503, json={"error": "History unavailable"})
        expect(p.locator("#notice")).to_contain_text("History unavailable")
        expect(p.locator("#send")).to_be_enabled()
        expect(p.locator("#title")).to_have_text("Beta")
        expect(editor).to_have_value("Edited while waiting")
        self.fresh.click()
        expect(editor).to_have_value("")
        p.get_by_role("button", name="Restore draft").click()
        expect(p.locator("#title")).to_have_text("Beta")
        expect(editor).to_have_value("Edited while waiting")
        self.assertEqual(self.posts, [])

    def test_rejected_first_post_preserves_both_drafts(self):
        p = self.launch()
        self.open_alpha()
        expect(p.locator("#title")).to_have_text("Alpha")
        editor = p.locator("#prompt")
        editor.fill("Alpha draft")
        self.fresh.click()
        restore = p.get_by_role("button", name="Restore draft")
        expect(restore).to_be_visible()
        editor.fill("Fresh draft")
        with p.expect_response("**/api/chat") as response:
            p.locator("#send").click()
        self.assertEqual(response.value.status, 503)
        self.assertEqual(len(self.posts), 1)
        self.assertIsNone(self.posts[0]["conversation_id"])
        self.assertEqual(self.posts[0]["prompt"], "Fresh draft")
        expect(p.locator("#send")).to_be_enabled()
        expect(editor).to_have_value("Fresh draft")
        expect(p.locator("#notice")).to_contain_text("Test model unavailable")
        expect(p.locator("#messages .welcome")).to_be_visible()
        expect(p.locator("#messages .message")).to_have_count(0)
        editor.clear()
        restore.click()
        expect(editor).to_have_value("Alpha draft")
        expect(p.locator("#title")).to_have_text("Alpha")
        self.assertEqual(len(self.fixture.db.transcript(self.alpha)["messages"]), 1)


if __name__ == "__main__":
    result = unittest.main(verbosity=2, exit=False).result
    if not result.wasSuccessful() or result.skipped:
        raise SystemExit(1)
