"""Exercise sidebar shortcuts and Inbox search with a disposable, read-only browser."""

import os
import re
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_accessibility_ui import luminance
from verify_projects_ui import open_workspace
from verify_quick_find_ui import fixture

from jarvis import model_controls
from jarvis.web import LocalServer

DESTINATIONS = (
    ("Inbox", "Library", "Imports", "files"),
    ("Models", "Settings", "Models", "model"),
    ("Tokens", "Settings", "Tokens", "limits"),
    ("Tools", "Settings", "Tools", "can do"),
)


def check_links(nav):
    expect(nav).to_have_accessible_name("Quick access")
    buttons = nav.get_by_role("button")
    expect(buttons).to_have_count(len(DESTINATIONS))
    # Composite each translucent shortcut over the solid lower sidebar surface.
    colors = buttons.evaluate_all("""buttons => {
        const ctx = document.createElement('canvas').getContext('2d');
        function paint(color) {
            ctx.fillStyle = color;
            ctx.fillRect(0,0,1,1);
            return '#' + [...ctx.getImageData(0,0,1,1).data].slice(0,3)
                .map(x => x.toString(16).padStart(2,'0')).join('');
        }
        return buttons.map(button => {
            const style = getComputedStyle(button);
            paint(style.getPropertyValue('--panel'));
            return [button.textContent, paint(style.backgroundColor),
                paint(getComputedStyle(button.querySelector('span')).color)];
        });
    }""")
    for label, background, foreground in colors:
        dark, light = sorted((luminance(background), luminance(foreground)))
        contrast = (light + 0.05) / (dark + 0.05)
        assert contrast >= 4.5, (label, contrast)
    assert nav.evaluate("""nav => [nav, ...nav.querySelectorAll('button, span')].every(el =>
        el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1)""")


def exercise(page, server, mobile):
    errors = []

    def read_only(route):
        request = route.request
        if request.url.startswith(server.origin + "/") and request.method == "GET":
            route.continue_()
        else:
            errors.append("Unexpected external request or write")
            route.abort()

    page.route("**/*", read_only)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(5000)
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#home-content")).to_contain_text("Photo library")
    nav = page.locator("#direct-links")
    menu = page.locator("#menu")
    prompt = page.locator("#prompt")

    def destination(view, section):
        expect(page.locator("#view-label")).to_have_text(view)
        tab = page.get_by_role("tab", name=section, exact=True, selected=True)
        expect(tab).to_be_focused()
        expect(page.get_by_role("tabpanel", name=section, exact=True)).to_be_visible()
        expect(nav.locator(".current")).to_have_id("go-" + section.lower())
        if mobile:
            expect(menu).to_have_attribute("aria-expanded", "false")
            expect(nav).to_be_hidden()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator("#workspace-view").evaluate(
            "el => el.scrollWidth <= el.clientWidth + 1"
        )

    open_workspace(page, "chat")
    draft = "Keep these notes unsent while I look around."
    prompt.fill(draft)
    for index, (label, view, section, purpose) in enumerate(DESTINATIONS):
        if index == 2:
            page.get_by_role("button", name="Switch to light theme").click()
            expect(page.locator("html")).to_have_attribute("data-theme", "light")
        if mobile:
            menu.tap()
            expect(menu).to_have_attribute("aria-expanded", "true")
            expect(page.locator("#close-menu")).to_be_focused()
        if not nav.is_visible():
            page.locator("#workspace-more").click()
        check_links(nav)
        button = nav.get_by_role("button", name=re.compile(rf"^Open {label} .*{purpose}"))
        expect(button).to_have_text(label)
        expect(button).to_have_attribute("type", "button")
        if mobile:
            button.tap()
        else:
            button.press("Enter")
        destination(view, section)

    page.get_by_role("button", name="Quick find").click()
    dialog = page.get_by_role("dialog", name="Quick find")
    field = dialog.get_by_role("combobox", name="Find a page or setting")
    expect(field).to_be_focused()
    field.fill("inbox")
    expect(dialog.get_by_role("option", selected=True)).to_contain_text("Imports")
    field.press("Enter")
    expect(dialog).to_be_hidden()
    destination("Library", "Imports")
    open_workspace(page, "chat")
    expect(prompt).to_have_value(draft)
    expect(nav.locator(".current")).to_have_count(0)
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        isolated = {
            "HOME": directory,
            "JARVIS_QWEN4_HOME": str(root / "qwen"),
            "JARVIS_MODEL_LAB_HOME": str(root / "lab"),
        }
        gpu = {"devices": [], "state": "unavailable"}
        memory = {"available_gib": 12, "total_gib": 16}
        with (
            sync_playwright() as playwright,
            playwright.chromium.launch() as browser,
            patch.dict(os.environ, isolated),
            patch.object(model_controls, "gpu_snapshot", return_value=gpu),
            patch.object(model_controls, "memory_snapshot", return_value=memory),
            LocalServer(("127.0.0.1", 0), fixture(root)) as server,
        ):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for width, height in ((1366, 768), (390, 844), (320, 680)):
                    mobile = width <= 760
                    with browser.new_context(
                        viewport={"width": width, "height": height},
                        has_touch=mobile,
                        reduced_motion="reduce",
                    ) as context:
                        exercise(context.new_page(), server, mobile)
                assert not server.app.agent.ollama.received
            finally:
                server.shutdown()
                thread.join(2)
    print(
        "Verified four shortcuts, Inbox search, drafts, focus and contrast on desktop and mobile."
    )


if __name__ == "__main__":
    main()
