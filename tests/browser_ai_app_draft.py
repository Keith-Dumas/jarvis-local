"""Chromium coverage for temporary AI app recovery with a fake model and empty home."""

import json
import os
import secrets
import tempfile
from pathlib import Path
from unittest.mock import patch

from browser_ai_apps import CHANGE, IDEA, REPLY, REVISED, SPEC, VALUES, fits
from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

from jarvis import prompt_studio

SLOT = "jarvis-ai-app-draft-v1"


def check(page, fixture, narrow):
    errors, posts = [], []
    response = SPEC

    def start(self, *, task, device, revision, design=False):
        assert device == "local"
        with self.app.lock:
            self.ident = secrets.token_hex(16)
            fields = {"spec": response} if design else {"answer": REPLY}
            self.result = dict(status="done", **fields)
            return {"id": self.ident}

    def intercept(route):
        request = route.request
        if not request.url.startswith(fixture.server.origin + "/"):
            errors.append("Unexpected external request")
            route.abort()
            return
        if request.method == "POST":
            posts.append(request.url.rsplit("/", 1)[-1])
        if request.url == fixture.server.origin + "/api/agents":
            route.fulfill(json={"agents": [], "job": None})
        else:
            route.continue_()

    page.set_default_timeout(6500)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/*", intercept)
    page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
    dialog = page.locator("#ai-app")

    def control(key):
        return dialog.locator("#ai-app-" + key)

    def launch(reload=False):
        if reload:
            page.reload()
        open_workspace(page, "agents")
        if narrow and not page.locator("#agent-build-app").is_visible():
            page.locator("#agent-window-toggle").click()
        page.locator("#agent-build-app").click()
        expect(dialog).to_be_visible()

    def draft():
        return page.evaluate("slot=>sessionStorage.getItem(slot)", SLOT)

    def generate():
        control("idea").fill(IDEA)
        control("design").click()
        expect(control("title")).to_have_text(response["title"])
        expect(control("retention")).to_contain_text("Unsaved")
        fits(dialog)

    def close():
        control("close").click()
        expect(dialog).to_be_hidden()

    with patch.object(prompt_studio.Studio, "start_app", start):
        launch()
        # A new open must work before the browser delivers the old close event.
        # A late event must also leave the new dialog in place.
        for dismiss in ("close", "cancel"):
            assert page.evaluate(
                """method => {
                  const previous = document.querySelector('#ai-app');
                  if (method === 'close') document.querySelector('#ai-app-close').click();
                  else previous.requestClose();
                  document.querySelector('#agent-build-app').click();
                  const current = document.querySelector('#ai-app');
                  return current !== previous && current?.open &&
                         document.querySelectorAll('#ai-app').length === 1;
                }""",
                dismiss,
            ), f"Immediate reopen failed after {dismiss}"
            expect(dialog).to_be_visible()
        control("demo").click()
        close()
        assert not draft()
        launch()
        generate()
        raw = draft()
        assert raw and fixture.app.token not in raw and IDEA not in raw and SPEC["title"] not in raw
        assert not page.evaluate("slot=>localStorage.getItem(slot)", SLOT)
        for index, value in enumerate(VALUES):
            field = control(f"field-{index}")
            field.select_option(value) if index == 2 else field.fill(value)
        control("action-0").click()
        expect(control("output")).to_have_text(REPLY)
        control("quick-save").click()
        expect(control("approve")).to_be_visible()
        assert not list(fixture.workspace.iterdir()) and draft() == raw
        assert page.evaluate("async()=> (await aiAppDraft.read(state.token)).spec") == SPEC
        before = posts.copy()
        launch(reload=True)
        expect(control("draft-title")).to_contain_text(SPEC["title"])
        fits(dialog)
        control("dismiss").click()
        expect(control("recovery")).to_be_hidden()
        close()
        fixture.agent.tools.policy = "read-only"
        launch(reload=True)
        control("restore").click()
        expect(control("retention")).to_contain_text("read-only")
        expect(control("quick-save")).to_be_hidden()
        expect(control("save")).to_be_hidden()
        close()
        fixture.agent.tools.policy = "ask"
        launch(reload=True)
        control("restore").click()
        expect(control("title")).to_have_text(SPEC["title"])
        expect(control("quick-save")).to_be_visible()
        expect(control("approve")).to_be_hidden()
        expect(control("output")).to_be_empty()
        expect(control("device")).to_have_value("local")
        for index in range(3):
            expect(control(f"field-{index}")).to_have_value("")
        assert posts == before
        assert not list(fixture.workspace.iterdir())
        response = REVISED
        control("change").fill(CHANGE)
        control("revise").click()
        expect(control("title")).to_have_text(REVISED["title"])
        assert draft() and draft() != raw
        close()
        launch()
        control("restore").click()
        expect(control("title")).to_have_text(REVISED["title"])
        control("quick-save").click()
        assert not list(fixture.workspace.iterdir())
        control("approve").click()
        expect(control("status")).to_contain_text("Saved")
        expect(control("quick-save")).to_be_hidden()
        assert not draft()
        saved = fixture.workspace / "apps/study-station.jarvis.json"
        assert json.loads(saved.read_text()) == REVISED
        close()
        launch()
        generate()
        control("quick-save").click()
        expect(control("status")).to_have_class("ai-error")
        expect(control("name")).to_be_focused()
        assert draft() and json.loads(saved.read_text()) == REVISED
        close()
        launch()
        control("clear").click()
        assert not draft()
        expect(control("recovery")).to_be_hidden()
        response = dict(SPEC, description="API key: fake-never-persist")
        generate()
        expect(control("retention")).to_contain_text("unavailable")
        assert not draft()
        close()
        launch()
        response = SPEC
        generate()
        close()
        assert draft()
        # Simulate a different local login in the same tab without relying on the lock event.
        fixture.app.token = "z" * 40
        page.evaluate("token=>sessionStorage.setItem('jarvis-token',token)", fixture.app.token)
        launch(reload=True)
        page.wait_for_function("slot=>!sessionStorage.getItem(slot)", arg=SLOT)
        expect(control("recovery")).to_be_hidden()
        generate()
        close()
        assert draft()
        with page.expect_navigation():
            page.locator("#lock").evaluate("b=>b.click()")
        expect(page.locator("#login")).to_be_visible()
        assert not draft()
        assert not errors, errors
        assert not fixture.provider.received
        assert json.loads(saved.read_text()) == REVISED


def main():
    browsers = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": browsers}),
        patch("jarvis.agent_nodes.exchange", side_effect=AssertionError("unexpected worker I/O")),
        sync_playwright() as p,
    ):
        browser = p.chromium.launch()
        for width, height in [(1366, 860), (320, 640)]:
            fixture = WebTests()
            fixture.setUp()
            page = browser.new_page(viewport=dict(width=width, height=height))
            try:
                check(page, fixture, narrow=width < 600)
                print(f"Passed {width}px · recover, revise, clear, save, lock and switch logins")
            finally:
                page.close()
                fixture.tearDown()
                fixture.doCleanups()
        browser.close()


if __name__ == "__main__":
    main()
