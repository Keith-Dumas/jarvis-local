"""Check model setup help and tool access without remote services or model requests."""

import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_quick_find_ui import fixture

from jarvis.inbox_organizer import InboxOrganizer
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer


def inspect(page, server, width, save):
    errors = []
    page.set_default_timeout(6000)
    page.on("pageerror", lambda error: errors.append(str(error)))

    def local(route):
        request = route.request
        if request.method == "GET" and request.url.startswith(server.origin + "/"):
            route.continue_()
        else:
            errors.append("Unexpected outbound request or action")
            route.abort()

    page.route("**/*", local)
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#home-content")).to_contain_text("Photo library")
    page.evaluate("selectWorkspace('chat')")
    prompt = page.locator("#prompt")
    prompt.fill("Do not send this draft")
    page.keyboard.press("Control+k")
    search = page.locator("#quick-dialog input")
    search.fill("external models")
    search.press("Enter")
    guide = page.locator("#getting-started")
    expect(guide).to_be_visible()
    choose = page.locator("#model-guide-kind")
    expect(choose).to_be_focused()
    for i, text in enumerate(
        (
            "ollama pull",
            "Modelfile",
            "codex login",
            "role letters",
            "Forget key",
            "SSH",
            "MODEL_TOOLS.md",
            "TLS pin",
        )
    ):
        choose.select_option(index=i)
        expect(guide.locator("ol")).to_contain_text(text)
        assert guide.evaluate("g=>g.scrollWidth<=g.clientWidth+1")
    choose.select_option(index=1)
    if save:
        guide.screenshot(path=save / f"guide-{width}.png")
    server.app.agent.ollama.models = lambda: ["new-demo:latest", "old-demo:latest"]
    guide.get_by_role("button", name="Open Models", exact=True).click()
    expect(page.locator("#model option[value='new-demo:latest']")).to_have_count(1)
    page.evaluate("document.getElementById('model').value='new-demo:latest'")
    picker = page.locator("#model")
    refresh = page.locator("#refresh-model-controls")
    with patch.object(server.app.agent.ollama, "models", side_effect=ConnectionError("offline")):
        refresh.click()
        expect(page.locator("#connection")).to_have_text("Ollama unavailable")
        expect(picker).to_have_value("new-demo:latest")
    refresh.click()
    expect(page.locator("#connection")).to_have_text("Connected to Ollama")
    expect(picker).to_have_value("new-demo:latest")
    server.app.agent.ollama.models = lambda: ["old-demo:latest"]
    with page.expect_request("**/api/model-settings") as forced:
        refresh.click()
    assert forced.value.headers.get("cache-control") == "no-cache"
    expect(page.locator("#model-controls-notice")).to_contain_text("no longer listed")
    expect(picker).to_have_value("")
    page.locator("#model-setup-guide").click()
    expect(guide).to_be_visible()
    page.keyboard.press("Escape")
    page.evaluate("selectWorkspaceSection('settings','tools')")
    tools = page.locator("#tool-catalog")
    cards = tools.locator(".tool-reference details:visible")
    expect(cards).to_have_count(30)
    tools.locator("select").select_option("project")
    expect(cards).to_have_count(12)
    tools.locator("select").select_option("ask")
    expect(cards).to_have_count(8)
    tools.locator("input").fill("inbox_move")
    expect(cards).to_have_count(1)
    cards.locator("summary").click()
    expect(cards).to_contain_text("Personal chat only")
    expect(cards).to_contain_text("sha256")
    assert tools.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    if save:
        tools.screenshot(path=save / f"tools-{width}.png")
    tools.locator("input").fill("unknown-label")
    expect(tools).to_contain_text("No matches")
    tools.get_by_role("button", name="Model setup guide").click()
    expect(guide).to_be_visible()
    page.keyboard.press("Escape")
    expect(prompt).to_have_value("Do not send this draft")
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as driver:
        root = Path(tmp)
        save = Path(os.environ["JARVIS_GUIDE_SHOTS"]) if os.getenv("JARVIS_GUIDE_SHOTS") else None
        with (
            patch.dict(os.environ, {"HOME": tmp, "JARVIS_QWEN4_HOME": str(root / "qwen")}),
            patch(
                "jarvis.model_controls.gpu_snapshot",
                return_value={"state": "unavailable", "devices": []},
            ),
            driver.chromium.launch() as browser,
        ):
            app = fixture(root)
            agent = app.agent
            agent.tools = ToolExecutor(
                agent.settings.workspace,
                agent.database,
                agent.retriever,
                inbox=InboxOrganizer(app.imports),
            )
            agent.tools.bind_security(app.protection.tool_read)
            with LocalServer(("127.0.0.1", 0), app) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    for width in (1366, 390, 320):
                        agent.ollama.models = lambda: ["old-demo:latest"]
                        with browser.new_context(
                            viewport={"width": width, "height": 810}
                        ) as context:
                            inspect(context.new_page(), server, width, save)
                finally:
                    server.shutdown()
                    thread.join(2)
            assert not agent.ollama.received
    print("Verified 7 model routes, a refreshed picker, 30 tools, policy filters and no writes.")


if __name__ == "__main__":
    main()
