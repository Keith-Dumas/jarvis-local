"""Create and resume each offline setup kit through the owner interface."""

import os
import tempfile
import zipfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

from jarvis import quick_docs


def download(page, panel):
    with page.expect_download() as item:
        panel.get_by_role("link", name="Download setup kit").click()
    with zipfile.ZipFile(item.value.path()) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    assert not any(b"PRIVATE KEY" in data for data in entries.values())
    return entries


def walk(fixture, page):
    errors = []
    page.set_default_timeout(8000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route(
        "**/*",
        lambda r: (
            r.continue_() if r.request.url.startswith(fixture.server.origin + "/") else r.abort()
        ),
    )
    page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
    add = page.get_by_role("button", name="Add PC", exact=True)
    panel = page.get_by_role("dialog", name="Add PC", exact=True)

    def click(label):
        panel.get_by_role("button", name=label, exact=True).click()

    for role, name in [
        ("Run an AI model", "Ash"),
        ("Check documents", "Elm"),
        ("Test a PC", "Oak"),
    ]:
        add.click()
        click(role)
        click("Create setup kit")
        field = panel.get_by_role("textbox", name="Name the other PC")
        expect(field).to_be_focused()
        field.fill(name)
        if role == "Run an AI model":
            click("Create setup kit")
            models = panel.get_by_role("combobox", name="Installed model")
            expect(models).to_be_focused()
            models.select_option("tiny4")
        click("Create setup kit")
        first = download(page, panel)
        assert any(entry.endswith("__main__.py") for entry in first)
        expect(panel).to_contain_text("Pair this PC")
        expect(panel).to_contain_text("Choose Open folder")
        copy = panel.get_by_role("button", name="Copy command", exact=True)
        expect(copy).to_be_hidden()
        panel.locator("summary").click()
        expect(copy).to_be_visible()
        expected = {
            "Run an AI model": "python3 -I jarvis-ai-helper.zip",
            "Check documents": "python3 -I jarvis-docs-helper.zip",
            "Test a PC": "python3 -I jarvis-helper.zip",
        }
        shown = copy.evaluate("button => button.closest('section, article, div').innerText")
        assert expected[role] in shown
        if role == "Check documents":
            assert "undefined" not in shown
            assert "result.hub_ip" not in shown
        assert panel.evaluate("p => p.scrollWidth <= p.clientWidth")
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()
        page.reload()
        add.click()
        card = panel.get_by_role("article").filter(has_text=name)
        card.get_by_role("button", name="Get kit again").click()
        assert first == download(page, panel)
        click("Choose pairing file")
        panel.get_by_label("Pairing file", exact=True).set_input_files(
            {"name": "example.json", "mimeType": "application/json", "buffer": b"{}"}
        )
        expect(panel.get_by_role("status")).to_contain_text("matching pairing file")
        click("Back")
        card.get_by_role("button", name="Cancel setup", exact=True).click()
        click("Keep setup")
        card.get_by_role("button", name="Cancel setup", exact=True).click()
        expect(panel).to_contain_text("SSH permission in place")
        click("Delete waiting key")
        expect(panel).to_contain_text("Setup cancelled on this computer")
        click("Back to Add PC")
        expect(panel.get_by_role("button", name=role, exact=True)).to_be_visible()
        expect(card).to_have_count(0)
        click("Close")
        expect(panel).to_be_hidden()

    # Only the final remote handshake is simulated. Check that a first-time
    # owner sees the correct next action, including the phone layout.
    acknowledgements = []
    failed = []

    def handshake(route):
        body = route.request.post_data_json if route.request.post_data else {}
        if body.get("action") == "preview":
            route.fulfill(
                json=dict(
                    label="Example",
                    target="Helper",
                    expires=1800000000,
                    fingerprint="demo",
                    revision="fixture",
                )
            )
        elif body.get("action") == "accept":
            assert body["confirmed"] is True
            if body["kind"] not in failed:
                failed.append(body["kind"])
                return route.fulfill(status=400, json={"error": "Helper offline"})
            acknowledgements.append(body["kind"])
            route.fulfill(json={"message": "Example connection"})
        else:
            route.fallback()

    page.route("**/api/pc-setup", handshake)
    for kind, action in [
        ("ai", "One remote agent"),
        ("docs", "Preview check"),
        ("compute", "Queue test"),
    ]:
        add.click()
        click("I have a pairing file")
        panel.get_by_label("Pairing file", exact=True).set_input_files(
            {
                "name": "jarvis-pair.json",
                "mimeType": "application/json",
                "buffer": ('{"kind":"' + kind + '"}').encode(),
            }
        )
        confirm = panel.get_by_role("button", name="Connect and test")
        expect(confirm).to_be_disabled()
        panel.get_by_role("checkbox").check()
        confirm.click()
        expect(panel).to_contain_text("Helper offline")
        expect(panel).to_contain_text("Check the other PC is awake")
        retry = panel.get_by_role("button", name="Retry connection")
        expect(retry).to_be_disabled()
        expect(panel.get_by_role("checkbox")).not_to_be_checked()
        assert kind not in acknowledgements
        panel.get_by_role("checkbox").check()
        retry.click()
        expect(panel).to_contain_text(action)
        expect(panel).to_contain_text("Delete both copies")
        assert panel.evaluate("p => p.scrollWidth <= p.clientWidth")
        click("Done")
        expect(panel).to_be_hidden()
    assert acknowledgements == ["ai", "docs", "compute"]
    # Forgetting a paired PC must not report it was just added again.
    removed = []

    def manage(route):
        if route.request.method == "GET":
            return route.fulfill(
                json=dict(
                    roles=["compute"],
                    paired=[
                        dict(
                            kind="compute",
                            name="demo",
                            label="Demo worker",
                            enabled=False,
                            revision="test",
                            expires=1800000000,
                        )
                    ],
                )
            )
        assert route.request.post_data_json == dict(
            action="forget", confirmed=True, kind="compute", name="demo", revision="test"
        )
        removed.append("demo")
        route.fulfill(json={"message": "Connection removed."})

    page.route("**/api/pc-setup", manage)
    page.locator("#home-pcs").click()
    roles = page.locator("#pc-roles")
    roles.locator("#pc-role-add").click()
    click("Manage paired PCs")
    click("Forget this PC")
    click("Forget connection")
    expect(panel).to_contain_text("Connection removed.")
    click("Done")
    expect(roles.locator("#pc-role-status")).to_have_text("PC list updated.")
    assert removed == ["demo"]
    roles.get_by_role("button", name="Done").click()
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory() as temp, ExitStack() as stack, sync_playwright() as pw:
        stack.callback(os.umask, os.umask(0o077))
        stack.enter_context(
            patch.dict(os.environ, {"HOME": temp, "JARVIS_HOME": str(Path(temp) / "app")})
        )
        stack.enter_context(patch.object(quick_docs, "_hub_ip", return_value="192.168.20.11"))
        for service in (
            "BackgroundJobs",
            "protection.Protection",
            "learning_web.LearningJobs",
            "InboxWatcher",
        ):
            stack.enter_context(patch("jarvis.web." + service + ".start"))
        browser = pw.chromium.launch()
        for width in (1366, 320):
            fixture = WebTests()
            fixture.setUp()
            page = browser.new_page(viewport=dict(width=width, height=640), reduced_motion="reduce")
            try:
                walk(fixture, page)
            finally:
                page.close()
                fixture.tearDown()
                fixture.doCleanups()
        browser.close()
    print("All three setup kits recovered after closing and refreshing on desktop and phone.")


if __name__ == "__main__":
    main()
