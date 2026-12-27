"""Check the Home shortcuts and device settings with disposable records."""

import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_agents_ui import LOCAL, REMOTE, RUNTIME
from verify_quick_find_ui import fixture

from jarvis.web import LocalServer


def first_run(page, server):
    """A fresh library can try a note and inspect every setup step without committing data."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(5000)
    models = []

    def read_only(route):
        request = route.request
        if request.method != "GET" or not request.url.startswith(server.origin + "/"):
            errors.append("Unexpected request")
            route.abort()
            return
        if request.url.endswith(("/api/dashboard", "/api/status")):
            result = route.fetch().json()
            if request.url.endswith("/api/dashboard"):
                result.update(
                    conversations=[],
                    projects=[],
                    imports={},
                    ocr={},
                    memory=dict(approved=0, pending=0, conflicts=0, sources_needing_review=0),
                )
                result["inbox"].update(scanned=0, files=[], counts={})
            else:
                result.update(models=models, display_name="Juniper", native_default=False)
            route.fulfill(json=result)
        else:
            route.continue_()

    page.route("**/*", read_only)
    page.goto(server.origin + "/#token=" + server.app.token)
    home = page.locator("#home-dialog")
    sample = page.locator("#home-sample")
    expect(sample).to_be_visible()

    def open_setup():
        summary = home.get_by_text("How to get started", exact=True)
        expect(summary).to_be_visible()
        if not summary.evaluate("el => el.parentElement.open"):
            summary.click()

    open_setup()
    expect(home.get_by_role("heading", name="Choose your first model", exact=True)).to_be_visible()
    expect(home.get_by_role("button", name="Set up local chat", exact=True)).to_be_visible()
    expect(home.locator(".home-metrics")).to_have_count(0)
    inspect = home.get_by_role("button", name="Inspect memory", exact=True)
    inspect.focus()
    page.evaluate("() => refreshHome()")
    expect(inspect).to_be_focused()
    output = os.getenv("JARVIS_PREVIEW_DIR")
    for theme in ("dark", "light"):
        if page.locator("html").get_attribute("data-theme") != theme:
            page.locator("#theme-toggle").click()
        for width in (320, 390, 768, 1280):
            page.set_viewport_size({"width": width, "height": 888})
            assert page.locator("#workspace-view").evaluate(
                "el => el.scrollWidth <= el.clientWidth + 1"
            )
            assert home.evaluate(
                """el => [...el.querySelectorAll('button')].every(
                    b => b.scrollWidth <= b.clientWidth+1)"""
            )
            if output:
                page.screenshot(path=str(Path(output) / f"new-{theme}-{width}.png"))
    # Opening the temporary model window from any shortcut must not infer,
    # register a device, or replace the normal chat draft.
    models_window = page.locator("#model-chat")
    for width in (320, 1280):
        page.set_viewport_size({"width": width, "height": 760})
        chooser = home.get_by_role("button", name="Model Chat", exact=True)
        chooser.press("Enter")
        expect(models_window).to_be_visible()
        page.keyboard.press("Escape")
        expect(chooser).to_be_focused()
        page.keyboard.press("Control+k")
        finder = page.locator("#quick-dialog input")
        finder.fill("talk to all three models at once")
        finder.press("Enter")
        expect(models_window).to_be_visible()
        page.keyboard.press("Escape")
        page.locator("#help-button").click()
        page.locator("#getting-started").get_by_role(
            "button", name="Model Chat", exact=True
        ).click()
        expect(models_window).to_be_visible()
        page.keyboard.press("Escape")
        expect(home).to_be_visible()
        menu = page.locator("#menu")
        if menu.is_visible():
            menu.click()
        nav = page.locator("#workspace-nav")
        expect(nav.get_by_role("button")).to_have_count(9)
        for quick in ("#nav-models", "#prompt-studio-open", "#nav-server"):
            expect(nav.locator(quick)).to_be_visible()
        more = page.locator("#workspace-more")
        more.press("Enter")
        expect(more).to_have_attribute("aria-expanded", "true")
        expect(nav.get_by_role("group")).to_have_count(3)
        assert nav.evaluate("""el => [...el.querySelectorAll('button')].every(
          b => b.scrollWidth<=b.clientWidth+1 && b.scrollHeight<=b.clientHeight+1)""")
        more.press("Space")
        expect(page.locator("#workspace-secondary")).to_be_hidden()
        if menu.is_visible():
            page.keyboard.press("Escape")
    sample.focus()
    page.keyboard.press("Enter")
    file = page.locator("#import-file")
    expect(page.locator("#library-section-imports")).to_be_visible()
    assert file.evaluate("el => el.files[0].name") == "fernlight-trail.txt"
    assert "Fernlight" in file.evaluate("el => el.files[0].text()")
    file.set_input_files({"name": "draft.txt", "mimeType": "text/plain", "buffer": b"keep"})
    page.locator("#open-home").click()
    sample.click()
    assert file.evaluate("el => el.files[0].name") == "draft.txt"
    for label, target in [
        ("Check models", "#settings-section-models"),
        ("Inspect memory", "#memory-section-approved"),
        ("Search library", "#knowledge-query"),
        ("Personal chat", "#prompt"),
    ]:
        page.locator("#open-home").click()
        if label != "Personal chat":
            open_setup()
        home.get_by_role("button", name=label, exact=True).click()
        expect(page.locator(target)).to_be_visible()
    models.append("fixture-chat")
    page.reload()
    open_setup()
    expect(home.get_by_text("Start a conversation", exact=True)).to_be_visible()
    expect(home.get_by_role("button", name="Choose a model")).to_be_visible()
    assert not errors, errors
    page.close()


def exercise(page, server):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(5000)
    page.route("**/api/runtime", lambda r: r.fulfill(json=RUNTIME))
    roster = dict(agents=[LOCAL, REMOTE], installed=False, job=None, download=None)
    page.route("**/api/agents", lambda r: r.fulfill(json=roster))
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#home-content")).to_contain_text("Photo library")
    page.locator("#home-open-chat").click()
    draft = page.locator("#prompt")
    draft.fill("Keep this private draft in the normal chat.")
    for width in (320, 390, 810, 1280):
        page.set_viewport_size({"width": width, "height": 760})
        page.locator("#open-model-chat").click()
        expect(page.locator("#model-chat")).to_be_visible()
        expect(page.locator("#mc-input")).to_have_value("")
        assert page.locator("#mc-send").evaluate("""button => {
          const text=document.createRange();
          text.selectNode(button.firstChild);
          return text.getClientRects().length===1;
        }""")
        page.keyboard.press("Escape")
        expect(draft).to_have_value("Keep this private draft in the normal chat.")
    page.locator("#open-home").click()
    output = os.getenv("JARVIS_PREVIEW_DIR")
    home = page.locator("#home-dialog")
    main = home.locator(".hub-actions")
    expect(main.get_by_role("button")).to_have_count(6)
    for label in (
        "Build software",
        "Minecraft mods",
        "Create image",
        "Start a project",
        "Ask anywhere",
        "Share with friends",
    ):
        expect(main.get_by_role("button", name=label, exact=True)).to_be_visible()
    # Both shortcuts open the destination directly, without posting the chat draft.
    home.get_by_role("button", name="My builds", exact=True).click()
    expect(page.locator("#build-shelf")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#build-shelf")).to_be_hidden()
    home.get_by_role("button", name="Minecraft mods", exact=True).click()
    expect(page.locator("#mod-quick")).to_be_visible()
    expect(page.locator("#mod-profile")).to_be_visible()
    page.locator("#hub-close").click()
    expect(draft).to_have_value("Keep this private draft in the normal chat.")
    home.get_by_text("More actions and settings", exact=True).click()
    shortcuts = page.get_by_role("group", name="Quick actions")
    expect(shortcuts.get_by_role("button")).to_have_count(6)
    for width in (320, 390, 768, 1080, 1280):
        page.set_viewport_size({"width": width, "height": 856})
        available = page.locator("#home-dialog").evaluate("el => el.clientWidth")
        columns = 2 if available <= 520 else 3 if available <= 930 else 6
        assert shortcuts.evaluate(
            """(el, cols) => {
                const buttons = [...el.children];
                return el.scrollWidth <= el.clientWidth + 1 &&
                    buttons.every(b => b.scrollWidth <= b.clientWidth + 1) &&
                    new Set(buttons.map(b => b.offsetLeft)).size === cols &&
                    new Set(buttons.map(b => b.offsetTop)).size === buttons.length / cols;
            }""",
            columns,
        )
        if output:
            page.screenshot(path=str(Path(output) / f"home-{width}.png"))
    page.locator("#home-build").click()
    expect(page.locator("#agent-prompt")).to_be_focused()
    expect(page.locator("#agent-stage")).to_be_empty()
    page.locator("#open-home").click()
    page.locator("#home-go-agents").click()
    panel = page.locator("#agent-panel")
    panel.locator(".agent-picks button").last.click()
    expect(page.locator("#agent-mode")).to_have_value("delegate")
    expect(page.locator("#agent-recipients")).to_contain_text("Only Worker1")
    panel.get_by_text("Try an example", exact=True).click()
    expect(page.locator("#agent-prompt")).to_have_value(
        "Suggest three tests for a function that returns the first item in a list. Include the empty list."
    )
    expect(page.locator("#agent-stage")).to_be_empty()
    expect(page.locator("#agent-panel input[type=checkbox]").first).not_to_be_checked()
    if output:
        page.screenshot(path=str(Path(output) / "agents.png"))
    panel.get_by_text("iPhone setup", exact=True).click()
    page.locator("#phone-transport").select_option("usb")
    expect(page.locator("#phone-link")).to_contain_text("Cable connected")
    page.locator("#phone-recheck").click()
    expect(page.locator("#phone-link")).to_contain_text("480 Mbps")
    page.go_back()
    expect(panel).to_be_visible()
    expect(page.locator("#agent-recipients")).to_contain_text("Only Worker1")
    page.go_forward()
    expect(page.locator("#phone-panel")).to_be_visible()
    # Switching groups and using browser history returns to the same live panel.
    category = page.locator("#settings-category")
    expect(category).to_have_value("devices")
    expect(page.locator("#settings-tools [role=tab]:visible")).to_have_count(2)
    category.select_option("ai")
    expect(page.locator("#settings-tools [role=tab]:visible")).to_have_count(3)
    page.locator("#settings-tab-tokens").click()
    category.select_option("devices")
    expect(page.locator("#settings-tab-phone")).to_have_attribute("aria-selected", "true")
    expect(page.locator("#phone-transport")).to_have_value("usb")
    page.go_back()
    expect(category).to_have_value("ai")
    expect(page.locator("#settings-tab-tokens")).to_have_attribute("aria-selected", "true")
    page.go_forward()
    expect(category).to_have_value("devices")
    page.keyboard.press("Control+k")
    page.locator("#quick-dialog input").fill("libray")
    page.keyboard.press("Enter")
    expect(page.locator("#library-category")).to_have_value("browse")
    page.locator("#knowledge-query").fill("Draft search")
    page.locator("#library-category").select_option("inbox")
    expect(page.locator("#library-tools [role=tab]:visible")).to_have_count(3)
    page.locator("#library-category").select_option("browse")
    expect(page.locator("#knowledge-query")).to_have_value("Draft search")
    for name, dest in (
        ("computers", "computer-panel"),
        ("phone", "phone-panel"),
        ("inbox", "imports"),
        ("learning", "learning-view"),
        ("activity", "settings-section-tokens"),
    ):
        page.locator("#open-home").click()
        page.locator("#home-go-" + name).click()
        expect(page.locator("#" + dest)).to_be_visible()
    page.keyboard.press("Control+k")
    page.locator("#quick-dialog input").fill("worker1")
    page.keyboard.press("Enter")
    expect(page.locator("#agent-prompt")).to_be_focused()
    page.locator("#open-home").click()
    manage = shortcuts.get_by_role("button", name="Manage PCs", exact=True)
    manage.focus()
    # Complete a dashboard refresh after focus lands but before activating the shortcut.
    page.evaluate("() => refreshHome()")
    expect(manage).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#settings-tab-computers")).to_have_attribute("aria-selected", "true")
    expect(page.locator("#computer-panel")).to_be_visible()
    assert not errors, errors


def main():
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.dict(
            os.environ, {"JARVIS_QWEN4_HOME": tmp + "/qwen", "JARVIS_MODEL_LAB_HOME": tmp + "/lab"}
        ),
    ):
        app = fixture(Path(tmp))
        with (
            LocalServer(("127.0.0.1", 0), app) as server,
            patch(
                "jarvis.phone_agent.iphone_usb_snapshot",
                return_value={"state": "observed", "links_mbps": [480]},
            ),
        ):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch()
                    try:
                        first_run(browser.new_page(reduced_motion="reduce"), server)
                        exercise(browser.new_page(reduced_motion="reduce"), server)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(2)
    print(
        "Verified Home shortcuts, setup focus, device selection, USB status, "
        "history and keyboard navigation."
    )


if __name__ == "__main__":
    main()
