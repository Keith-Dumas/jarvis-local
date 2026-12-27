"""Check Quick find, preserved drafts and Learning controls on disposable data."""

import os
import tempfile
import threading
from pathlib import Path
from time import monotonic
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import Provider

from jarvis import qwen4, qwen4_trial
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.model_controls import save_policy
from jarvis.projects import ProjectService
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


def fixture(root):
    settings = Settings(
        root,
        root / "workspace",
        root / "db.sqlite3",
        "http://127.0.0.1:1",
        "qwen3.5:4b",
        "test",
        4,
        20,
        import_watch=False,
    )
    settings.initialize()
    db, provider = Database(settings.database), Provider()
    provider.models = lambda: [qwen4.ABLITERATED_MODEL, qwen4.MODEL]
    retriever = Retriever(db, provider, "test")
    agent = JarvisAgent(
        settings, db, provider, retriever, ToolExecutor(settings.workspace, db, retriever)
    )
    save_policy(db, "qwen4_abliterated")
    app = WebApp(agent)
    for title in (
        "Compare totals in the budget files",
        "Collect ideas for the weekly planner",
        "Find my notes about local chat models",
        "Plan the next release of JARVIS",
        "Where did I leave off on the photo library?",
    ):
        db.create_conversation(title)
    for title in ("Weekly planner", "Photo library", "JARVIS Local"):
        ProjectService(db).create(title)
    for index in range(8):
        db.upsert_memory(f"example_{index}", f"Sample preference {index}")
    for name in ("budget", "journal", "models", "photos", "plans"):
        path = settings.inbox / (name + ".md")
        path.write_text(f"Example {name} notes for a local project.")
        app.imports.import_path(path)
    (settings.inbox / "pending.txt").write_text("Review this sample first.")
    return app


def check_edited_forms(page, learning):
    # Return an old preview after an edit. Neither form should offer approval for
    # content from the previous draft or filters.
    def submit_then_edit(path, button, field, update, response):
        pending = []
        pattern = "**/api/learning/" + path
        page.route(pattern, lambda route: pending.append(route))
        button.click()
        deadline = monotonic() + 5
        while not pending and monotonic() < deadline:
            page.wait_for_timeout(10)
        assert len(pending) == 1
        field.fill(update)
        pending[0].fulfill(json=response)
        page.wait_for_function("() => !learningAction")
        page.unroute(pattern)
        expect(field).to_have_value(update)

    draft = {
        "kind": "grounded",
        "question": "First draft",
        "answer": "Previous answer",
        "revision": "a" * 64,
    }
    submit_then_edit(
        "candidates?*",
        learning.get_by_role("button", name="Find examples", exact=True),
        learning.locator("#learning-platform"),
        "chatgpt",
        {
            "candidates": [dict(draft, kind="style", state="pending", records=[{"id": "fixture"}])],
        },
    )
    expect(learning.get_by_role("checkbox", name="Include this reply")).to_have_count(0)
    disclosure = learning.get_by_text("Add a question from a source", exact=True)
    disclosure.click()
    learning.get_by_label("Record ID").fill("c" * 64)
    learning.get_by_label("Exact excerpt").fill("Example quote")
    learning.get_by_label("Question", exact=True).fill(draft["question"])
    answer = learning.get_by_label("Reviewed answer", exact=True)
    answer.fill(draft["answer"])
    submit_then_edit(
        "grounded",
        learning.get_by_role("button", name="Preview example"),
        answer,
        "Updated answer",
        draft,
    )
    expect(learning.get_by_role("button", name="Approve example")).to_have_count(0)
    disclosure.click()


def check_common_intents(page):
    """Exercise plain-language search without sending a task or changing model power."""
    field = page.locator("#quick-dialog").get_by_role("combobox")
    selected = page.locator("#quick-options [aria-selected=true] span")
    editor = page.locator("#prompt")
    writes = []

    def record(request):
        if request.method == "POST":
            writes.append(request.url.split("/api/")[-1].split("?")[0])

    def find(query, label):
        page.keyboard.press("Control+k")
        expect(field).to_be_focused()
        field.fill(query)
        expect(selected).to_have_text(label)
        field.press("Enter")
        expect(field).to_be_hidden()

    page.on("request", record)
    find("chat history", "Saved chats")
    expect(page.locator("#conversation-query")).to_be_focused()
    earlier = "Plan the next release of JARVIS"
    page.locator("#conversation-items").get_by_role("button", name=earlier).click()
    expect(page.locator("#title")).to_have_text(earlier)
    draft = "Private unfinished reply."
    editor.fill(draft)
    find("How do I start a new chat?", "New chat")
    expect(editor).to_have_value("")
    expect(editor).to_be_focused()
    expect(page.locator("#messages .welcome")).to_be_visible()
    page.get_by_role("button", name="Restore draft").click()
    expect(page.locator("#title")).to_have_text(earlier)
    expect(editor).to_have_value(draft)
    find("build software", "Build software")
    build = page.locator("#agent-prompt")
    expect(build).to_be_focused()
    build.fill("Build a test app")
    for query in ("Make an app", "write code", "build a website", "build me a game"):
        find(query, "Build software")
        expect(build).to_be_focused()
        expect(build).to_have_value("Build a test app")
    find("How do I search messages?", "Search")
    expect(page.locator("#knowledge-query")).to_be_focused()
    find("scan a document", "Images / PDFs")
    expect(page.locator("#library-section-images")).to_be_visible()
    find("Why is the model slow?", "Runtime")
    expect(page.locator("#settings-section-runtime")).to_be_visible()
    find("How many tokens?", "Tokens")
    expect(page.locator("#settings-section-tokens")).to_be_visible()
    # Record the selected editor mode, without starting the external editor.
    page.evaluate("""() => {
        window.realEditor = window.openFrameEditor;
        window.openFrameEditor = (...args) => { window.editorArguments = args; };
    }""")
    try:
        for query, mode in (
            ("Create a comic", "comic"),
            ("Edit a video", "video"),
            ("Enhance a video", "enhance"),
            ("Edit a photo", "image"),
        ):
            find(query, "Video, photo & comic editor")
            assert page.evaluate("window.editorArguments") == [mode]
    finally:
        page.evaluate("() => { window.openFrameEditor = window.realEditor; }")
    find("change model", "Models")
    expect(page.locator("#settings-section-models")).to_be_visible()
    find("change tokens", "Tokens")
    expect(page.locator("#settings-section-tokens")).to_be_visible()
    find("train my model", "Learning")
    expect(page.locator("#learning-view")).to_be_visible()
    for query in (
        "turn off AI",
        "change PC role",
        "switch to Compute",
        "load model",
        "unload",
        "unload Qwen",
    ):
        find(query, "My PCs")
        controls = page.get_by_role("dialog", name="PC roles")
        expect(controls).to_be_visible()
        controls.get_by_role("button", name="Done", exact=True).click()
        expect(controls).to_have_count(0)
    for query in ("Web search", "search the internet"):
        find(query, "Web search")
        web = page.locator("#chat-web-query")
        expect(web).to_be_focused()
        expect(web).to_have_value("")
        page.keyboard.press("Escape")
        expect(web).to_be_hidden()
        expect(editor).to_have_value(draft)
    find("personal chat", "Chat")
    expect(page.locator("#title")).to_have_text(earlier)
    expect(editor).to_have_value(draft)
    find("model chat", "Model Chat")
    expect(page.locator("#model-chat")).to_be_visible()
    page.locator("#mc-close").click()
    expect(page.locator("#model-chat")).to_be_hidden()
    expect(editor).to_have_value(draft)
    find("new conversation", "New chat")
    expect(editor).to_have_value("")
    find("saved chats", "Saved chats")
    expect(page.locator("#conversation-query")).to_be_focused()
    expect(build).to_have_value("Build a test app")
    find("view all conversations", "Saved chats")
    expect(page.locator("#conversation-items").get_by_role("button", name=earlier)).to_be_visible()
    expect(page.locator("#conversation-items button")).to_have_count(5)
    # A visible control can still sit below the viewport. Check before clicks
    # (Playwright scrolls clicked elements into view automatically).
    more = page.locator("#workspace-more")
    if more.get_attribute("aria-expanded") == "true":
        more.click()
    for width, height in ((1280, 720), (1024, 576)):
        page.set_viewport_size({"width": width, "height": height})
        for expanded in (False, True):
            for selector in ("#lock", "#conversation-query", "#new-chat", "#workspace-more"):
                expect(page.locator(selector)).to_be_in_viewport(ratio=0.98)
            if expanded:
                expect(page.locator("#workspace-nav [data-view=compute]")).to_be_in_viewport()
            more.click()
        expect(page.locator("#workspace-nav [data-view=home]")).to_be_in_viewport()
    page.remove_listener("request", record)
    assert not writes, writes


def exercise(page, server, output):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def only_fixture(route):
        if route.request.url.startswith(server.origin + "/"):
            route.continue_()
        else:
            errors.append("Unexpected external request")
            route.abort()

    page.route("**/*", only_fixture)
    page.set_default_timeout(6000)
    page.goto(server.origin + "/#token=" + server.app.token)
    dialog = page.locator("#quick-dialog")
    field = dialog.get_by_role("combobox")
    view = page.locator("#view-label")
    prompt = page.locator("#prompt")
    learning = page.locator("#learning-view")
    model = learning.get_by_label("Training model", exact=True)

    def capture(name):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator("#workspace-view").evaluate(
            "el => el.scrollWidth <= el.clientWidth + 1"
        )
        page.screenshot(path=str(output / f"jarvis-redesign-{name}.png"))

    def quick(query, destination):
        page.keyboard.press("Control+k")
        expect(field).to_be_focused()
        field.fill(query)
        field.press("Enter")
        expect(dialog).to_be_hidden()
        expect(view).to_have_text(destination)

    expect(page.locator("#home-content")).to_contain_text("Photo library")
    page.locator(".home-hero h2").click()
    capture("home")
    page.locator(".home-hero").get_by_role("button", name="Personal chat", exact=True).click()
    expect(view).to_have_text("Chat")
    expect(prompt).to_be_focused()
    capture("chat")
    draft = "Keep this unsent thought when changing pages."
    prompt.fill(draft)
    page.keyboard.press("Control+k")
    expect(field).to_be_focused()
    expect(dialog.get_by_role("option", selected=True)).to_have_text("Home")
    field.press("ArrowUp")
    expect(dialog.get_by_role("option", selected=True)).to_contain_text("Recovery")
    field.press("ArrowDown")
    expect(dialog.get_by_role("option", selected=True)).to_have_text("Home")
    field.fill("no result 1234")
    expect(dialog.get_by_role("status")).to_contain_text("No matching pages")
    field.press("Enter")
    expect(dialog).to_be_visible()
    field.press("Escape")
    expect(prompt).to_be_focused()
    expect(prompt).to_have_value(draft)
    page.evaluate("setBusy(true)")
    page.keyboard.press("Control+k")
    expect(dialog).to_be_hidden()
    page.evaluate("setBusy(false)")
    page.keyboard.press("Control+k")
    field.fill("library")
    capture("quick-find")
    field.fill("sort files")
    field.press("Enter")
    expect(page.get_by_role("tab", name="Inbox organizer")).to_have_attribute(
        "aria-selected", "true"
    )
    quick("manage pcs", "Settings")
    expect(page.locator("#computer-panel")).to_be_visible()
    quick("training", "Learning")
    expect(model).to_have_value(qwen4.ABLITERATED_MODEL)
    expect(learning.get_by_text("Original model is active.")).to_be_visible()
    details = learning.locator(".learning-filters")
    platform = details.get_by_label("Platform", exact=True)
    expect(platform).to_be_hidden()
    learning.locator("h2").click()
    capture("learning")
    details.locator("summary").click()
    platform.fill("instagram")
    learning.get_by_label("Minimum new examples").fill("12")
    quick("conversations", "Chat")
    expect(prompt).to_have_value(draft)
    quick("adapters", "Learning")
    expect(platform).to_have_value("instagram")
    expect(learning.get_by_label("Minimum new examples")).to_have_value("12")
    expect(model).to_have_value(qwen4.ABLITERATED_MODEL)

    check_edited_forms(page, learning)

    # Use a synthetic GET response to verify that raw IDs stay inside disclosure
    # controls and that untrusted messages are only ever rendered as text.
    def preview(route):
        route.fulfill(
            json={
                "model": qwen4.ABLITERATED_MODEL,
                "digest": "a" * 64,
                "count": 1,
                "train_count": 1,
                "evaluation_count": 0,
                "holdout_groups": [],
                "pairs": [
                    {
                        "id": "style:" + "b" * 64,
                        "group": "source:thread:" + "c" * 64,
                        "question": "<img src=invalid>",
                        "answer": "Example answer",
                    }
                ],
            }
        )

    page.route("**/api/learning/preview?*", preview)
    learning.get_by_text("Review training dataset", exact=True).click()
    example = learning.locator(".learning-examples details")
    expect(example.locator("summary")).to_contain_text("Your reply")
    expect(example.get_by_text("Example ID", exact=False)).to_be_hidden()
    example.locator("summary").click()
    expect(example.get_by_text("Example ID", exact=False)).to_contain_text("b" * 64)
    expect(example.get_by_text("Group ID", exact=False)).to_contain_text("c" * 64)
    expect(example.locator("img")).to_have_count(0)
    expect(example.get_by_text("<img src=invalid>", exact=True)).to_be_visible()
    learning.get_by_text("Review training dataset", exact=True).click()
    expect(example).to_have_count(0)
    details.locator("summary").click()
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator("#workspace-view").evaluate("el => {el.scrollTop = 0}")
    capture("learning-mobile")
    page.locator("#quick-find").click()
    field.fill("home")
    # Several shortcuts are grouped under Home. The exact page must rank first.
    home = dialog.get_by_role("option", name="Home", exact=True)
    expect(home).to_have_attribute("aria-selected", "true")
    home.click()
    expect(view).to_have_text("Home")
    capture("home-mobile")
    page.locator("#menu").click()
    expect(page.locator("#sidebar")).to_have_class("sidebar open")
    page.keyboard.press("Control+k")
    expect(field).to_be_focused()
    expect(page.locator("#sidebar")).to_be_hidden()
    field.fill("conversations")
    chat = dialog.get_by_role("option", name="Chat", exact=True)
    expect(chat).to_have_attribute("aria-selected", "true")
    chat.click()
    expect(view).to_have_text("Chat")
    expect(prompt).to_have_value(draft)
    expect(prompt).to_be_visible()
    page.set_viewport_size({"width": 320, "height": 730})
    page.locator("#quick-find").click()
    capture("quick-find-mobile")
    dialog.get_by_role("button", name="Close quick find").click()
    expect(dialog).to_be_hidden()
    expect(page.locator(".workspace-shell")).not_to_have_attribute("inert", "")
    page.set_viewport_size({"width": 1366, "height": 768})
    check_common_intents(page)
    assert not errors, errors


def main():
    output = Path(__file__).resolve().parents[1] / "dist"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        isolated = {
            "JARVIS_QWEN4_HOME": str(root / "qwen"),
            "JARVIS_MODEL_LAB_HOME": str(root / "lab"),
        }
        with (
            patch.dict(os.environ, isolated),
            patch.object(qwen4_trial, "installed", return_value=True),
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
                            page = browser.new_page(
                                viewport={"width": 1440, "height": 950}, reduced_motion="reduce"
                            )
                            exercise(page, server, output)
                            worker.assert_not_called()
                            assert not app.agent.ollama.received
                        finally:
                            browser.close()
                finally:
                    server.shutdown()
                    thread.join(2)
    print("Verified Quick find, drafts, model selection, dataset disclosures and mobile layouts.")


if __name__ == "__main__":
    main()
