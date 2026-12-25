"""Check the live tool catalog, examples and unsent drafts in disposable local chats."""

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

NEW_TOOLS = {
    "inbox_search",
    "code_map",
    "frame_prompt",
    "read_page",
    "security_host",
    "security_network",
    "security_devices",
    "security_alerts",
    "workspace_checksum",
    "workspace_compare",
    "library_status",
    "runtime_resources",
}


def exercise(page, server, width):
    errors = []
    page.set_default_timeout(6000)
    page.on("pageerror", lambda error: errors.append(str(error)))

    def local_only(route):
        req = route.request
        if (
            req.method == "GET"
            and req.url.startswith(server.origin + "/")
            and not req.url.startswith(server.origin + "/api/defense")
        ):
            route.continue_()
        else:
            errors.append("Unexpected external request, check or action")
            route.abort()

    page.route("**/*", local_only)
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#home-content")).to_contain_text("Photo library")
    catalog = page.locator("#tool-catalog")
    cards = catalog.locator(".tool-reference details:visible")
    query = catalog.locator("#tool-search")
    prompt = page.locator("#prompt")
    access = catalog.get_by_label("Filter tools by access")

    def task(name):
        return catalog.locator(".tool-categories").get_by_role("button", name=name, exact=True)

    def open_tools(expected=30):
        page.evaluate(
            "async()=>{ selectWorkspaceSection('settings','tools',{refresh:false}); await refreshToolCatalog(); }"
        )
        expect(cards).to_have_count(expected)

    def layout(name):
        for selector in ("#tool-catalog", "#workspace-view", "body"):
            assert page.locator(selector).evaluate("e=>e.scrollWidth<=e.clientWidth+1"), (
                width,
                selector,
            )
        if os.getenv("JARVIS_FIXTURE_SCREENSHOTS"):
            page.screenshot(
                path=Path(os.environ["JARVIS_FIXTURE_SCREENSHOTS"])
                / f"model-tools-{width}-{name}.png"
            )

    open_tools()
    expect(catalog.locator(".tool-prompt button")).to_have_count(30)
    for tool in NEW_TOOLS:
        example = catalog.locator(f'details[data-tool="{tool}"] .tool-prompt span').text_content()
        assert example.startswith(f"Use {tool} ")
    layout("catalog")
    for group, n in (
        ("System", 3),
        ("Library", 3),
        ("Inbox", 10),
        ("Workspace", 7),
        ("Learning", 2),
        ("Frame Studio", 1),
        ("Security", 4),
    ):
        task(group).click()
        expect(cards).to_have_count(n)
        expect(task(group)).to_have_attribute("aria-pressed", "true")
    query.fill("network")
    expect(cards).to_have_count(1)
    access.select_option("project")
    expect(cards).to_have_count(0)
    expect(catalog).to_contain_text("No matches")
    catalog.get_by_role("button", name="Reset filters").click()
    expect(cards).to_have_count(30)
    expect(query).to_be_focused()
    query.fill("read_page")
    expect(cards).to_have_count(1)
    cards.locator("summary").click()
    expect(cards).to_contain_text("Needs approval")
    expect(cards).to_contain_text("Personal and project chats")
    cards.get_by_role("button", name="Try in chat", exact=True).click()
    expect(prompt).to_be_focused()
    expect(prompt).to_have_value("Use read_page on https://example.org/ and summarize it.")
    assert page.evaluate("state.hasDraft && !state.busy")
    prompt.fill("")
    open_tools()
    query.fill("Frame Studio")
    expect(cards).to_have_count(1)
    cards.locator("summary").click()
    expect(cards).to_contain_text("Read only")
    expect(cards).to_contain_text("Personal and project chats")
    expect(cards).to_contain_text("wan22")
    cards.get_by_role("button", name="Try in chat", exact=True).click()
    expect(prompt).to_be_focused()
    assert prompt.input_value().startswith("Use frame_prompt ")
    assert page.evaluate("state.hasDraft && !state.busy")
    prompt.fill("")
    open_tools()
    query.fill("workspace_compare")
    expect(cards).to_have_count(1)
    cards.locator("summary").click()
    expect(cards).to_contain_text("Personal and project chats")
    expect(cards).to_contain_text("left")
    expect(cards).to_contain_text("right")
    layout("example")
    insert = catalog.get_by_role("button", name="Try in chat", exact=True)
    insert.click()
    expect(prompt).to_be_focused()
    assert prompt.input_value().startswith("Use workspace_compare ")
    assert page.evaluate("state.hasDraft && !state.busy")
    prompt.fill("My existing draft")
    open_tools()
    query.fill("write_file")
    cards.locator("summary").click()
    expect(cards).to_contain_text("Needs approval")
    insert.click()
    expect(prompt).to_have_value("My existing draft")
    expect(catalog).to_be_visible()
    catalog.get_by_role("button", name="Return to draft").click()
    expect(prompt).to_be_focused()
    prompt.fill("")
    page.evaluate("newConversation({id:'example-project',name:'Example project'})")
    open_tools()
    query.fill("security_alerts")
    cards.locator("summary").click()
    insert.click()
    assert page.evaluate("state.project.id") == "example-project"
    expect(prompt).to_have_value("")
    expect(cards).to_contain_text("Personal chat only")
    catalog.get_by_role("button", name="Start personal chat").click()
    expect(prompt).to_be_focused()
    assert page.evaluate("state.project===null && !state.busy")
    assert prompt.input_value().startswith("Use security_alerts ")
    # A policy change affects both the live list and the access filter.
    with patch.object(server.app.agent.tools, "policy", "read-only"):
        open_tools(22)
        expect(catalog).to_contain_text("Read-only policy")
        access.select_option("project")
        expect(cards).to_have_count(8)
        access.select_option("ask")
        expect(cards).to_have_count(0)
        layout("empty")
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as driver:
        root = Path(tmp)
        with (
            driver.chromium.launch() as browser,
            patch.dict(os.environ, {"HOME": tmp, "JARVIS_QWEN4_HOME": str(root / "qwen")}),
            patch(
                "jarvis.model_controls.gpu_snapshot",
                return_value={"state": "unavailable", "devices": []},
            ),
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
                    for width in (1366, 768, 390, 320):
                        with browser.new_context(
                            viewport={"width": width, "height": 900}
                        ) as context:
                            exercise(context.new_page(), server, width)
                finally:
                    server.shutdown()
                    thread.join(2)
            assert not agent.ollama.received
    print(
        "Verified the live tool catalog, filters, safe examples and draft preservation at four widths."
    )


if __name__ == "__main__":
    main()
