"""Offline operator view with a synthetic check of a paired research PC."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import test_release
from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright

from jarvis import build_remote


def exercise(page, fixture):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route(
        "**/*",
        lambda route: (
            route.continue_()
            if route.request.url.startswith(fixture.server.origin + "/")
            else route.abort()
        ),
    )
    page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
    page.set_default_timeout(7000)
    open_workspace(page, "compute")
    panel = page.locator("#research-panel")
    expect(panel).to_be_visible()
    choice = panel.locator("select")
    check = panel.locator("#research-check")
    status = panel.locator("#research-status")
    expect(choice).to_have_value("auto")
    check.click()
    expect(status).to_contain_text("Connected")
    choice.select_option("local")
    expect(status).to_contain_text("Saved")
    expect(check).to_be_disabled()
    choice.select_option("all")
    expect(check).to_be_enabled()
    expect(status).to_contain_text("Saved")
    choice.select_option("auto")
    expect(status).to_contain_text("Saved")
    expect(choice).to_be_enabled()
    assert panel.evaluate("p => p.scrollWidth <= p.clientWidth + 1")
    card = page.locator("#remote-python-panel")
    expect(card).to_be_visible()
    card.locator("summary").click()
    page.locator("#remote-python-health").click()
    expect(page.locator("#remote-python-status")).to_contain_text("Connected")
    page.locator("#remote-python-list").click()
    row = page.locator("#remote-python-files input").first
    expect(row).to_be_visible()
    row.check()
    page.locator("#remote-python-preview").click()
    expect(page.locator("#remote-python-manifest")).to_contain_text("sample.py")
    page.locator("#remote-python-back").click()
    expect(page.locator("#remote-python-confirm")).to_be_hidden()
    page.locator("#remote-python-preview").click()
    page.locator("#remote-python-run").click()
    expect(page.locator("#remote-python-status")).to_contain_text("Passed")
    expect(page.locator("#remote-python-output")).to_contain_text("<b>plain text</b>")
    assert not page.locator("#remote-python-output b").count()
    assert card.evaluate("p => p.scrollWidth <= p.clientWidth + 1")
    assert not errors, errors


def main():
    browsers = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(
            os.environ,
            HOME=home,
            PLAYWRIGHT_BROWSERS_PATH=browsers,
            JARVIS_RESEARCH_NODE="1",
            JARVIS_BUILD_CHECK="1",
        ),
        patch.object(build_remote._client(), "health", return_value=True),
        patch.object(
            build_remote._client(),
            "run",
            return_value={"status": "passed", "output": "<b>plain text</b>", "seconds": 0.01},
        ),
        patch("jarvis.research_node.health", return_value=True),
        patch("jarvis.compute._probe", return_value=("unavailable", None)),
        sync_playwright() as pw,
    ):
        folder = Path(home) / ".config/jarvis/research"
        folder.mkdir(mode=0o700, parents=True)
        (folder / "mode").write_text("auto")
        browser = pw.chromium.launch()
        for width, height in [(1366, 860), (320, 640), (390, 844)]:
            f = test_release.WebTests()
            f.setUp()
            (f.agent.tools.files.root / "sample.py").write_text("print(1)")
            page = browser.new_page(viewport=dict(width=width, height=height))
            try:
                exercise(page, f)
                print("Passed", width, height)
            finally:
                page.close()
                f.tearDown()
                f.doCleanups()
        browser.close()


if __name__ == "__main__":
    main()
