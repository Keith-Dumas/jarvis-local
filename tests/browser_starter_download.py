"""Exercise the first local download from the browser, including cancel and retry."""

import os
import tempfile
import threading
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

from jarvis import model_setup, routing


def run(browser, width):
    errors = []
    fixture = WebTests()
    fixture.setUp()
    page = browser.new_page(viewport={"width": width, "height": 720}, reduced_motion="reduce")
    try:
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.route(
            "**/*",
            lambda r: (
                r.continue_()
                if r.request.url.startswith(fixture.server.origin + "/")
                else r.abort()
            ),
        )
        page.set_default_timeout(7000)
        app = fixture.app
        setup = app.model_setup
        setup.enabled = True
        setup.bundled = True
        models = []

        def installed_models():
            if not models and not first.is_set():
                raise ConnectionRefusedError
            return models.copy()

        fixture.provider.models = installed_models
        first = threading.Event()

        installed = routing.STARTER_MODELS[1]
        if width == 320:
            installed = installed.lower()

        def pull(tag):
            if not first.is_set():
                setup._update("downloading", "Downloading model files…", downloaded=25, total=100)
                first.set()
                setup.cancel.wait(20)
                return
            assert tag == routing.STARTER_MODELS[1]
            models.append(installed)
            setup._update("ready", "Download verified.")

        setup._ensure_engine = lambda: True
        setup._pull = pull
        page.goto(fixture.server.origin + "/#token=" + app.token)
        expect(page.locator("#connection")).to_have_text("Ready for setup")
        expect(page.locator("body")).not_to_contain_text(
            "Local model service status is unavailable."
        )
        button = page.locator("#home-model-setup")
        button.click()
        panel = page.locator("#setup-local-model")
        select = panel.locator("select")
        expect(select).to_have_value(routing.STARTER_MODELS[1])
        expect(panel.locator("label")).to_be_visible()
        assert panel.evaluate("p=>p.scrollWidth<=p.clientWidth+1")
        assert not first.is_set()
        panel.get_by_role("button", name="Download 1.95 GB").click()
        expect(panel.get_by_role("progressbar")).to_be_visible()
        panel.get_by_text("Run in background").click()
        page.reload()
        button.click()
        expect(panel).to_contain_text("25%")
        panel.get_by_text("Stop download").click()
        expect(panel).to_contain_text("Stopped.")
        panel.get_by_role("button", name="Download 1.95 GB").click()
        panel.get_by_role("button", name="Start chatting").click()
        expect(page.locator("#model")).to_have_value(installed)
        assert not errors, errors
        print("First-run picker, background, reload, cancel, retry and selection passed", width)
    finally:
        page.close()
        fixture.tearDown()
        fixture.doCleanups()


def main():
    with tempfile.TemporaryDirectory() as temp, ExitStack() as stack, sync_playwright() as pw:
        stack.callback(os.umask, os.umask(0o077))
        stack.enter_context(
            patch.dict(os.environ, {"HOME": temp, "JARVIS_HOME": str(Path(temp) / "app")})
        )
        stack.enter_context(
            patch.object(
                model_setup, "memory_snapshot", return_value=dict(total_gib=7.7, available_gib=5)
            )
        )
        for name in (
            "BackgroundJobs",
            "protection.Protection",
            "learning_web.LearningJobs",
            "InboxWatcher",
        ):
            stack.enter_context(patch("jarvis.web." + name + ".start"))
        browser = pw.chromium.launch()
        for width in (1366, 320):
            run(browser, width)
        browser.close()


if __name__ == "__main__":
    main()
