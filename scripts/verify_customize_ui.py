"""Exercise display customization on a disposable instance. No model or live records."""

import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import open_workspace
from verify_quick_find_ui import fixture

from jarvis import qwen4
from jarvis.web import LocalServer


def exercise(browser, server, width):
    page = browser.new_page(viewport={"width": width, "height": 830}, color_scheme="light")
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def local_only(route):
        if route.request.url.startswith(server.origin + "/"):
            route.continue_()
        else:
            route.abort()
            errors.append("Unexpected browser request")

    page.route("**/*", local_only)
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#home-content")).to_contain_text("Photo library")
    root = page.locator("html")
    dlg = page.locator("#customize-dialog")

    def el(name):
        return page.locator("#customize-" + name)

    def layout():
        for section in (dlg, el("preview"), page.locator("#settings-view")):
            assert section.evaluate("e=>e.scrollWidth<=e.clientWidth+2"), (section, width)

    def open_editor():
        open_workspace(page, "settings")
        el("open").click()
        expect(dlg).to_be_visible()
        layout()

    def choose(name):
        el(name).check()
        expect(el(name)).to_be_checked()

    def ask():
        el("request").fill("Please give me a unique cinematic display.")
        el("suggest").click()

    team = server.app.team
    job = {"id": "b" * 32, "status": "running"}
    success = dict(status="done", answer='{"accent":"violet","text":"large"}')
    with (
        patch.object(team, "start", return_value=job) as start,
        patch.object(team, "wait", return_value=success) as wait,
        patch.object(team, "interrupt", return_value={"status": "cancelled"}) as stop,
    ):
        # All three entry points must leave the active page and edits intact.
        open_workspace(page, "chat")
        draft = "Preserve this draft"
        page.locator("#prompt").fill(draft)
        menu = page.locator("#menu")
        if menu.is_visible():
            menu.click()
        page.locator("#workspace-more").click()
        expect(el("sidebar")).to_have_accessible_name("Appearance")
        el("sidebar").press("Enter")
        expect(dlg).to_be_visible()
        expect(menu).to_have_attribute("aria-expanded", "false")
        choose("accent-violet")
        page.keyboard.press("Escape")
        expect(dlg).to_be_hidden()
        expect(menu if menu.is_visible() else el("sidebar")).to_be_focused()
        expect(root).to_have_attribute("data-ja-accent", "blue")
        for query in ("appearance", "change the colour and look of JARVIS", "customize jarvis"):
            page.locator("#quick-find").click()
            search = page.locator("#quick-dialog input")
            search.fill(query)
            expect(page.locator("#quick-options [aria-selected=true]")).to_contain_text(
                "Appearance"
            )
            search.press("Enter")
            expect(dlg).to_be_visible()
            expect(el("apply")).to_be_disabled()
            el("close").click()
            expect(page.locator("#view-label")).to_have_text("Chat")
            expect(page.locator("#prompt")).to_have_value(draft)

        # A split marker in a completed response is safe text with one explicit
        # action. User messages, near misses and HTML remain literal.
        chunks = [
            {"message": {"content": "<img src=x> [Open Appearance] [Open app"}},
            {"message": {"content": "earance] to preview."}, "done": True},
        ]
        # This synthetic Qwen reply should not depend on the host's available RAM.
        with (
            patch("jarvis.routing.available_memory_gib", return_value=qwen4.MIN_RAM_GIB),
            patch.object(server.app.agent.ollama, "chat_stream", return_value=chunks),
        ):
            page.locator("#prompt").fill("Repeat this test phrase [Open appearance]")
            page.locator("#send").click()
            action = page.locator("#messages").get_by_role(
                "button", name="Open appearance", exact=True
            )
            expect(action).to_have_count(1)
            expect(page.locator("#messages .user button")).to_have_count(0)
            expect(page.locator("#messages .assistant img")).to_have_count(0)
            expect(page.locator("#messages .assistant .message-body")).to_contain_text(
                "<img src=x> [Open Appearance] Open appearance to preview."
            )
            expect(dlg).to_be_hidden()
            expect(page.locator("#send")).to_be_enabled()
            action.click()
            expect(dlg).to_be_visible()
            expect(el("apply")).to_be_disabled()
            choose("theme-light")
            el("close").click()
            expect(action).to_be_focused()
            expect(root).to_have_attribute("data-theme", "dark")
            if menu.is_visible():
                menu.click()
            page.locator("#conversation-items button.selected").click()
            # Wait for the saved page to replace the previous, identical button.
            expect(page.locator("#send")).to_be_enabled()
            expect(action).to_have_count(1)
            action.press("Enter")
            expect(dlg).to_be_visible()
            el("close").click()
            expect(page.locator("#view-label")).to_have_text("Chat")
        assert page.evaluate("""() => {
            // A readback of a saved note, partial reply or tool request is data.
            const root = document.createDocumentFragment();
            const items = [
                {role: "tool"}, {metadata: {partial: true}},
                {metadata: {tool_calls: [{}]}}, {turn_id: 2}, {turn_id: 3}
            ];
            renderTranscriptMessages({
                turns: [
                    {id: 1, status: "complete", route: {}, sources: []},
                    {id: 2, status: "cancelled", route: {}, sources: []},
                    {id: 3, status: "complete", route: {response_mode: "approved_memory"}, sources: []}
                ],
                messages: items.map((item,id) => ({id, role: "assistant", turn_id: 1,
                    content: "[Open appearance]", ...item}))
            }, root);
            return !root.querySelector(".chat-appearance");
        }""")
        # Exercise the real, model-free guide through the chat HTTP stream.
        provider = server.app.agent.ollama
        with (
            patch.object(provider, "chat_stream", side_effect=AssertionError) as chat,
            patch.object(provider, "embed", side_effect=AssertionError) as embed,
        ):
            for index, query in enumerate(
                ("Make a new area in JARVIS where I can customize the colour and look", "/tools"),
                start=2,
            ):
                page.locator("#prompt").fill(query)
                page.locator("#send").click()
                expect(action).to_have_count(index)
                expect(page.locator("#route")).to_contain_text("JARVIS tools")
                expect(page.locator("#route")).not_to_contain_text("Unknown model")
                latest = page.locator("#messages .assistant").last
                expect(latest.locator(".answer-evidence-summary")).to_contain_text("No model used")
                expect(latest.locator(".generation-stats")).to_have_count(0)
                if query == "/tools":
                    count = len(server.app.agent.tools.catalog_access())
                    expect(latest).to_contain_text(f"This chat has {count} tools.")
                    expect(latest).to_contain_text("write_file")
                expect(dlg).to_be_hidden()
                action.last.click()
                expect(dlg).to_be_visible()
                expect(el("apply")).to_be_disabled()
                choose("theme-light")
                expect(el("preview")).to_have_attribute("data-theme", "light")
                expect(root).to_have_attribute("data-theme", "dark")
                choose("theme-dark")
                expect(el("preview")).to_have_attribute("data-theme", "dark")
                el("close").click()
            chat.assert_not_called()
            embed.assert_not_called()
        start.assert_not_called()
        open_editor()
        expect(el("undo")).to_be_disabled()
        expect(el("apply")).to_be_disabled()
        choose("density-compact")
        choose("theme-system")
        expect(el("preview")).to_have_attribute("data-theme", "light")
        expect(root).to_have_attribute("data-theme", "dark")
        start.assert_not_called()
        with patch.object(qwen4, "assets", return_value=True):
            ask()
            expect(el("status")).to_contain_text("Qwen 4 preview")
        assert start.call_args.kwargs["mode"] == "solo"
        assert start.call_args.kwargs["agents"] == []
        assert start.call_args.kwargs["allow_tools"] is False
        assert "unique cinematic" in start.call_args.kwargs["prompt"]
        expect(el("preview")).to_have_attribute("data-ja-accent", "violet")
        expect(el("preview")).to_have_attribute("data-ja-density", "compact")
        expect(root).to_have_attribute("data-ja-accent", "blue")
        expect(el("changes").locator("li")).to_have_count(4)
        expect(el("apply")).to_be_in_viewport()
        expect(el("close")).to_be_in_viewport()
        layout()
        el("apply").click()
        expect(root).to_have_attribute("data-ja-accent", "violet")
        expect(root).to_have_attribute("data-ja-text", "large")
        expect(root).to_have_attribute("data-ja-density", "compact")
        expect(root).to_have_attribute("data-theme", "light")
        assert (
            page.locator("#chat-view #prompt").evaluate("e=>parseInt(getComputedStyle(e).fontSize)")
            > 16
        )
        assert "cinematic" not in page.evaluate("JSON.stringify(localStorage)")
        page.keyboard.press("Escape")
        expect(dlg).not_to_be_visible()
        expect(el("open")).to_be_focused()
        page.reload()
        expect(page.locator("#home-content")).to_contain_text("Photo library")
        open_editor()
        expect(el("request")).to_have_value("")
        expect(el("theme-system")).to_be_checked()
        page.emulate_media(color_scheme="dark")
        expect(root).to_have_attribute("data-theme", "dark")
        page.emulate_media(color_scheme="light")
        expect(root).to_have_attribute("data-theme", "light")
        el("undo").click()
        expect(root).to_have_attribute("data-theme", "dark")
        expect(root).to_have_attribute("data-ja-accent", "blue")
        expect(el("undo")).to_be_disabled()
        if width == 1360:
            for bad in (
                '{"accent":"teal","extra":"<img src=x>"}',
                '{"accent":"teal","theme":"url(example)"}',
                '{"text":"large","text":"standard"}',
                '{"__proto__":{"theme":"light"}}',
                '{"accent":["amber"]}',
                '[{"theme":"light"}]',
                'Here is your response: {"text":"large"}',
                '```json\n{"theme":"dark"}\n```',
                "{}",
            ):
                wait.return_value = {"status": "done", "answer": bad}
                with patch.object(qwen4, "assets", return_value=True):
                    ask()
                    expect(el("status")).to_contain_text("No valid")
                    expect(el("apply")).to_be_disabled()
                    expect(dlg.locator("img")).to_have_count(0)
            wait.return_value = {"status": "running"}
            with patch.object(qwen4, "assets", return_value=True):
                with page.expect_response(lambda r: "/api/agents/job?" in r.url):
                    ask()
                with page.expect_response(lambda r: r.url.endswith("/api/agents/cancel")):
                    el("stop").click()
                stop.assert_called_once_with(job["id"], False)
                expect(el("status")).to_contain_text("stopped")
                release = threading.Event()
                entered = threading.Event()

                def delayed(*args, **kwargs):
                    entered.set()
                    release.wait(5)
                    return success

                wait.side_effect = delayed
                try:
                    with page.expect_request(lambda req: "/api/agents/job?" in req.url):
                        ask()
                    with page.expect_response(lambda r: r.url.endswith("/api/agents/cancel")):
                        choose("theme-light")
                finally:
                    release.set()
                assert entered.is_set()
                expect(el("theme-light")).to_be_checked()
                expect(el("accent-blue")).to_be_checked()
                expect(el("status")).to_contain_text("Preview only")
                choose("theme-dark")
                wait.side_effect = None
        with patch.object(qwen4, "assets", return_value=None):
            ask()
            expect(el("status")).to_contain_text("unavailable")
        choose("accent-teal")
        el("apply").click()
        expect(root).to_have_attribute("data-ja-accent", "teal")
        el("reset").click()
        expect(el("preview")).to_have_attribute("data-ja-accent", "blue")
        expect(root).to_have_attribute("data-ja-accent", "teal")
        el("apply").click()
        expect(root).to_have_attribute("data-ja-accent", "blue")
        choose("accent-amber")
        el("close").click()
        expect(root).to_have_attribute("data-ja-accent", "blue")
        page.locator("#theme-toggle").click()
        expect(root).to_have_attribute("data-theme", "light")
        el("open").click()
        expect(el("theme-light")).to_be_checked()
        expect(el("accent-blue")).to_be_checked()
        layout()
        assert not errors, errors
    page.close()


def main():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        with (
            sync_playwright() as p,
            p.chromium.launch() as browser,
            patch.dict(os.environ, {"HOME": folder, "JARVIS_QWEN4_HOME": str(root / "qwen")}),
            LocalServer(("127.0.0.1", 0), fixture(root)) as server,
        ):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for width in (1360, 390, 320):
                    exercise(browser, server, width)
            finally:
                server.shutdown()
                thread.join(2)
    print("Verified Appearance in navigation, Quick find, chat, previews and undo at three widths.")


if __name__ == "__main__":
    main()
