"""Exercise Help on disposable JARVIS data, without a model or writes."""

import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_quick_find_ui import fixture

from jarvis.web import LocalServer


def exercise(page, server):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def only_local_reads(route):
        request = route.request
        if request.method == "GET" and request.url.startswith(server.origin + "/"):
            route.continue_()
        else:
            errors.append(f"Unexpected {request.method} request to {request.url}")
            route.abort()

    page.route("**/*", only_local_reads)
    page.set_default_timeout(5000)
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#home-content")).to_contain_text("Photo library")
    help_button = page.get_by_role("button", name="Help", exact=True)
    guide = page.get_by_role("dialog", name="Getting started")
    quick = page.locator("#quick-dialog")
    prompt = page.locator("#prompt")
    view = page.locator("#view-label")

    def topic(name):
        return guide.locator("summary").filter(has_text=name)

    def check_fit():
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert guide.evaluate(
            """el => el.scrollHeight <= el.clientHeight + 1 &&
            [el, el.querySelector('.guide-topics')].every(node =>
                node.scrollWidth <= node.clientWidth + 1)"""
        )

    help_button.click()
    expect(guide.get_by_role("button", name="Close help")).to_be_focused()
    check_fit()
    page.keyboard.press("Escape")
    expect(help_button).to_be_focused()
    page.keyboard.press("?")
    expect(guide).to_be_visible()
    page.keyboard.press("Control+k")
    expect(guide).to_be_hidden()
    search = quick.get_by_role("combobox")
    expect(search).to_be_focused()
    search.fill("help")
    search.press("Enter")
    expect(quick).to_be_hidden()
    guide.get_by_role("button", name="Put example in chat").click()
    expect(prompt).to_be_focused()
    expect(prompt).to_have_value("What do you remember about me? Show the sources for each fact.")
    prompt.fill("Keep this unsent draft")
    prompt.press("End")
    prompt.press("?")
    draft = "Keep this unsent draft?"
    expect(prompt).to_have_value(draft)
    expect(guide).to_be_hidden()
    help_button.click()
    guide.get_by_role("button", name="Return to draft").click()
    expect(prompt).to_be_focused()
    expect(prompt).to_have_value(draft)

    page.evaluate("setBusy(true)")
    page.keyboard.press("?")
    expect(guide).to_be_hidden()
    expect(help_button).to_be_hidden()
    page.evaluate("setBusy(false); state.approval={id:'sample'}")
    help_button.click()
    expect(guide).to_be_hidden()
    page.evaluate("state.approval=null")
    help_button.click()
    page.evaluate("setBusy(true)")
    expect(guide).to_be_hidden()
    page.evaluate("setBusy(false)")

    destinations = (
        ("model and token", "Model settings", "settings", "models"),
        ("model and token", "Adjust tokens", "settings", "tokens"),
        ("Import", "Check imports", "library", "imports"),
        ("Import", "Organize inbox", "library", "organizer"),
        ("Import", "Search library", "library", "search"),
        ("tool requests", "Available tools", "settings", "tools"),
        ("tool requests", "View tool audit", "activity", "audit"),
        ("Save memories", "Check accounts", "memory", "accounts"),
        ("Save memories", "Review facts", "memory", "review"),
        ("Save memories", "Open Learning", "learning", None),
        ("Use agents", "Manage computers", "settings", "computers"),
        ("Run a task on iPhone", "Open iPhone settings", "settings", "phone"),
        ("Troubleshoot", "Check runtime", "settings", "runtime"),
        ("Troubleshoot", "View jobs", "activity", "jobs"),
        ("Troubleshoot", "Backup options", "settings", "recovery"),
    )
    for name, action, destination, panel in destinations:
        help_button.click()
        topic(name).click()
        check_fit()
        guide.get_by_role("button", name=action, exact=True).click()
        expect(guide).to_be_hidden()
        expect(view).to_have_text(destination.title())
        if panel:
            expect(page.locator(f"#{destination}-section-{panel}")).to_be_visible()
        expect(prompt).to_have_value(draft)

    page.locator("#theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    for width, height in ((390, 780), (320, 560), (740, 320)):
        page.set_viewport_size({"width": width, "height": height})
        help_button.click()
        topic("Import").focus()
        page.keyboard.press("Enter")
        expect(guide.locator("code")).to_have_text(str(server.app.agent.settings.inbox))
        check_fit()
        topic("Use agents").click()
        expect(guide.get_by_role("button", name="Manage computers")).to_be_visible()
        check_fit()
        guide.get_by_role("button", name="Find a page").click()
        expect(search).to_be_focused()
        search.fill("getting started")
        search.press("Enter")
        expect(guide).to_be_visible()
        page.keyboard.press("?")
        expect(guide).to_be_hidden()
    expect(prompt).to_have_value(draft)
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        isolated = {
            "JARVIS_QWEN4_HOME": str(root / "qwen"),
            "JARVIS_MODEL_LAB_HOME": str(root / "lab"),
        }
        gpu = {"state": "unavailable", "devices": []}
        with (
            patch.dict(os.environ, isolated),
            patch("jarvis.model_controls.gpu_snapshot", return_value=gpu),
            patch("jarvis.runtime.gpu_snapshot", return_value=gpu),
            patch("jarvis.qwen4.gpu_snapshot", return_value=gpu),
            patch("jarvis.qwen4_trial.gpu_snapshot", return_value=gpu),
        ):
            app = fixture(root)
            with LocalServer(("127.0.0.1", 0), app) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with (
                        patch.object(app.learning.backend, "_run") as worker,
                        sync_playwright() as p,
                    ):
                        browser = p.chromium.launch()
                        try:
                            exercise(browser.new_page(reduced_motion="reduce"), server)
                            worker.assert_not_called()
                            assert not app.agent.ollama.received
                        finally:
                            browser.close()
                finally:
                    server.shutdown()
                    thread.join(2)
    print("Verified Help, keyboard navigation, preserved drafts and read-only destinations.")


if __name__ == "__main__":
    main()
