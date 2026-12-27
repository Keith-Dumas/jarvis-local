"""Optional Chromium test on a disposable workspace. No real portal or model calls."""

import hashlib
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright
from test_agent_build import StarterBuilds
from test_release import WebTests
from test_task_tools import action, step, write

from jarvis import agents


def check(page, fixture, *, narrow):
    errors = []
    shelf_calls = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "request", lambda req: shelf_calls.append(req.url) if "/api/builds" in req.url else None
    )
    page.set_default_timeout(5000)
    page.route("**/api/agents", lambda route: route.fulfill(json={"agents": [], "job": None}))
    page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
    open_workspace(page, "agents")
    page.locator("#agent-prompt").fill("keep this draft")
    if narrow:
        page.locator("#agent-window-toggle").click()
    button = page.locator("#agent-my-builds")
    expect(button).to_be_visible()
    assert not shelf_calls
    button.click()
    dialog = page.locator("#build-shelf")
    expect(dialog).to_be_visible()
    expect(dialog.locator("article")).to_have_count(4)
    expect(dialog.locator("img")).to_have_count(0)
    expect(dialog).to_contain_text("Compile check passed")
    expect(dialog).to_contain_text("My <img> game")
    assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+2")
    search = dialog.get_by_role("searchbox")
    language = dialog.get_by_role("combobox", name="Filter files by language")
    language.select_option("Python")
    expect(dialog.locator("article")).to_have_count(1)
    expect(dialog.locator("article")).to_contain_text("sort.py")
    language.select_option("")
    expect(dialog.locator("article")).to_have_count(4)
    search.fill("no such file")
    expect(dialog).to_contain_text("No matching builds")
    search.fill("sort_items")
    expect(dialog).to_contain_text("No matching builds")
    assert not any(url.endswith("/builds/map") for url in shelf_calls)
    dialog.get_by_role("button", name="Search code").click()
    hit = dialog.get_by_role("button", name="Definition sort_items at line 3")
    expect(hit).to_be_visible()
    expect(dialog.locator("article")).to_have_count(1)
    expect(dialog).not_to_contain_text("return sorted")
    assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+2")
    hit.click()
    expect(dialog.locator('.shelf-lines [aria-current="true"]')).to_have_text("def sort_items(xs):")
    dialog.get_by_role("button", name="Back").click()
    expect(hit).to_be_focused()
    dialog.get_by_role("button", name="All files").click()
    expect(dialog.locator("article")).to_have_count(4)
    search.fill("collections")
    search.press("Enter")
    expect(dialog.get_by_role("button", name="Import collections at line 1")).to_be_visible()
    search.fill("Godot")
    game = dialog.locator("article")
    expect(game).to_have_count(1)
    expect(game.locator("h3")).to_have_text("Copper Cliffs")
    expect(game).to_contain_text("Import in Godot 4")
    expect(game).to_contain_text("F5 to play")
    expect(game).not_to_contain_text("PRIVATE")
    assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+2")
    with patch("jarvis.build_shelf._show_folder") as portal:
        game.get_by_role("button", name="Copy path").click()
        expect(dialog).to_contain_text("Copied the path for Copper Cliffs")
        assert page.evaluate("navigator.clipboard.readText()") == str(
            fixture.workspace / "Copper Cliffs/project.godot"
        )
        portal.assert_not_called()
        game.get_by_role("button", name="Show in folder").click()
        expect(dialog).to_contain_text("Asked the desktop to show Copper Cliffs")
        portal.assert_called_once()
    search.fill("rust")
    expect(dialog.locator("article")).to_have_count(1)
    assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+2")
    dialog.get_by_role("button", name="Copy path").click()
    expect(dialog).to_contain_text("Copied the path")
    assert page.evaluate("navigator.clipboard.readText()") == str(
        fixture.workspace / "My <img> game/main.rs"
    )
    with patch("jarvis.build_shelf._show_folder") as portal:
        dialog.get_by_role("button", name="Show in folder").click()
        expect(dialog).to_contain_text("Asked the desktop")
        portal.assert_called_once()
    source = fixture.workspace / "My <img> game/main.rs"
    source.write_text("changed")
    dialog.get_by_role("button", name="Refresh").click()
    expect(dialog).to_contain_text("No recent check")
    source.write_text("fn main() {}")
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(button).to_be_focused()
    expect(page.locator("#agent-prompt")).to_have_value("keep this draft")
    assert not errors, errors


def check_delivery(page, fixture):
    """Build here → two human decisions → actual sandbox → version-bound shelf evidence."""
    if not fixture.tools.sandbox.doctor()[0]:
        print("Skipping end-to-end script check because command isolation is unavailable.")
        return
    steps = iter(
        [
            {
                "tool_calls": [
                    {
                        "function": {
                            "name": "write_file",
                            "arguments": {"path": "count.py", "content": "print(55)"},
                        }
                    }
                ]
            },
            {
                "tool_calls": [
                    {
                        "function": {
                            "name": "run_command",
                            "arguments": {"argv": ["python3", "count.py"]},
                        }
                    }
                ]
            },
            {"content": "All done."},
        ]
    )

    def answer(*args, **kwargs):
        yield {"message": next(steps), "done": True, "eval_count": 16, "eval_duration": 10**9}

    with (
        patch("jarvis.web.qwen4.assets", return_value=True),
        patch("jarvis.routing.available_memory_gib", return_value=48),
        patch.object(fixture.provider, "models", return_value=[agents.MODEL]),
        patch.object(fixture.provider, "chat_stream", side_effect=answer),
    ):
        page.locator("#agent-prompt").fill("Write count.py and verify it prints 55.")
        page.locator("#agent-build-here").click()
        build = page.locator("#agent-builder")
        build.get_by_role("button", name="Start build").click()
        for tool in ("write_file", "run_command"):
            expect(build.locator("#approval-name")).to_have_text(tool)
            for selector in ("#deny", "#allow"):
                control = build.locator(selector)
                expect(control).to_be_in_viewport(ratio=0.99)
                assert control.evaluate("""b => {
                    const r=b.getBoundingClientRect();
                    return b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
                }""")
            build.get_by_role("button", name="Allow this action").click()
        expect(build).to_contain_text("The output was 55.")
        expect(build.locator(".build-meter")).to_contain_text("16.0 tok/s")
        expect(build.locator(".build-meter")).to_contain_text("1 file saved")
        expect(build.locator("#agent-builder-log .message")).to_have_count(1)
        rows = build.locator("#agent-builder-log details")
        expect(rows).to_have_count(2)
        expect(rows.first.locator("pre")).to_have_count(0)
        rows.first.locator("summary").click()
        expect(rows.first).to_contain_text("print(55)")
        # A newer unrelated file should not bury this build's entry point.
        (fixture.workspace / "other.py").write_text("print(42)")
        build.get_by_role("button", name="My builds").click()
        dialog = page.locator("#build-shelf")
        card = dialog.locator("article").filter(has_text="count.py")
        expect(dialog.locator("article").first).to_contain_text("count.py")
        expect(card).to_contain_text("From this reply")
        expect(card).to_contain_text("Script exited successfully")
        page.keyboard.press("Escape")
        expect(build).to_be_visible()
        build.get_by_role("button", name="Close", exact=True).click()

        # A clean exit can still fail the requested behavior. A nonzero
        # exit must also be visible without having to expand the tool log.
        for name, code, label in (
            ("wrong.py", "print(45)", "Output did not match the request"),
            ("error.py", "raise SystemExit(7)", "Command exited with code 7"),
        ):
            steps = iter(
                [
                    step(write(name, code)),
                    step(action("run_command", argv=["python3", name])),
                    step(text="All passed."),
                    step(text="Everything works."),
                ]
            )
            page.locator("#agent-prompt").fill(f"Write {name} and verify it prints 55.")
            page.locator("#agent-build-here").click()
            build.get_by_role("button", name="Start build").click()
            for tool in ("write_file", "run_command"):
                expect(build.locator("#approval-name")).to_have_text(tool)
                build.get_by_role("button", name="Allow this action").click()
            expect(build.locator("#agent-builder-stage")).to_contain_text("A check failed")
            expect(build.locator(".build-problem summary")).to_have_text(label)
            expect(build).not_to_contain_text("Everything works.")
            build.get_by_role("button", name="My builds").click()
            card = dialog.locator("article").filter(has_text=name)
            expect(card).to_contain_text("Script failed")
            page.keyboard.press("Escape")
            build.get_by_role("button", name="Close", exact=True).click()

        def refused(*args, **kwargs):
            fn = {"name": "write_file", "arguments": {"path": "denied.py", "content": "pass"}}
            yield {"message": {"tool_calls": [{"function": fn}]}, "done": True}

        with patch.object(fixture.provider, "chat_stream", side_effect=refused):
            page.locator("#agent-prompt").fill("Write denied.py.")
            page.locator("#agent-build-here").click()
            build.get_by_role("button", name="Start build").click()
            build.locator("#deny").click()
            expect(build.locator("#agent-builder-stage")).to_contain_text("declined")
            expect(build.get_by_role("button", name="My builds")).to_be_hidden()
            assert not (fixture.workspace / "denied.py").exists()
            build.get_by_role("button", name="Close", exact=True).click()


def check_starter(browser):
    """A fresh PC can build with the selected starter and no Qwen 4 weights."""
    fixture = StarterBuilds()
    fixture.setUp()
    # Registries can return lowercase quant names. Keep the exact installed spelling.
    fixture.large = fixture.large.lower()
    fixture.engine.tags[0]["name"] = fixture.large
    page = browser.new_page(viewport={"width": 1280, "height": 760})
    try:
        app = fixture.fixture
        page.set_default_timeout(6500)
        page.route("**/api/agents", lambda route: route.fulfill(json={"agents": [], "job": None}))
        page.goto(app.server.origin + "/#token=" + app.app.token)
        open_workspace(page, "chat")
        picker = page.locator("#model")
        picker.select_option(fixture.large)
        open_workspace(page, "agents")
        fixture.engine.replies = [
            step(write("hello.py", "print('Hello')")),
            step(text="Try hello.py"),
        ]
        page.locator("#agent-prompt").fill("Write hello.py")
        page.locator("#agent-build-here").click()
        dialog = page.locator("#agent-builder")
        with page.expect_request("**/api/agents/build") as posted:
            dialog.get_by_role("button", name="Start build").click()
        assert posted.value.post_data_json == {"prompt": "Write hello.py", "starter": fixture.large}
        expect(dialog.locator("#approval-name")).to_have_text("write_file")
        expect(dialog.locator(".build-meter")).to_contain_text(fixture.large + " · Offline")
        dialog.get_by_role("button", name="Allow this action").click()
        expect(dialog.locator("#agent-builder-log .message")).to_contain_text("hello.py")
        assert (app.workspace / "hello.py").read_text() == "print('Hello')"
        assert not fixture.engine.replies
        expect(picker).to_have_value(fixture.large)
    finally:
        page.close()
        fixture.doCleanups()


def check_many(page, fixture):
    """Rendering a page is independent of search, and edits still begin as drafts."""
    for i in range(100):
        path = fixture.workspace / f"sample-{i:02}.py"
        path.write_text(f"print({i})")
        os.utime(path, (1800000000 + i, 1800000000 + i))
    calls = []
    page.on("request", lambda r: calls.append(r.url) if "/api/builds" in r.url else None)
    page.route("**/api/agents", lambda route: route.fulfill(json={"agents": [], "job": None}))
    page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
    open_workspace(page, "chat")
    page.locator("#chat-builds").click()
    dialog = page.locator("#build-shelf")
    rows = dialog.locator("article")
    expect(rows).to_have_count(12)
    expect(dialog.locator(".shelf-info")).to_contain_text("12 of 100")
    dialog.get_by_role("button", name="Show 12 more files").click()
    expect(rows).to_have_count(24)
    field = dialog.get_by_role("searchbox")
    field.fill("sample-00 python")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("sample-00.py")
    assert len(calls) == 1
    rows.get_by_role("button", name="Preview source").click()
    expect(dialog.locator(".shelf-lines")).to_have_text("print(0)")
    dialog.get_by_role("button", name="Continue in chat").click()
    expect(dialog).to_have_count(0)
    draft = page.locator("#prompt").input_value()
    assert 'Path: "sample-00.py"' in draft and "print(0)" not in draft
    assert not fixture.app.approvals.pending


def main():
    browsers = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": browsers}),
        patch("jarvis.build_shelf._portal_available", return_value=True),
        patch("jarvis.agent_nodes.exchange", side_effect=AssertionError("unexpected worker I/O")),
    ):
        fixture = WebTests()
        fixture.setUp()
        try:
            ws = fixture.workspace
            (ws / "My <img> game").mkdir()
            source = ws / "My <img> game/main.rs"
            source.write_text("fn main() {}")
            (ws / "Snake.html").touch()
            (ws / "sort.py").write_text(
                "import collections\n\ndef sort_items(xs):\n    return sorted(xs)\n"
            )
            (ws / "Copper Cliffs").mkdir()
            (ws / "Copper Cliffs/project.godot").write_text('config/name="PRIVATE"')
            chat = fixture.db.create_conversation("demo")
            turn = fixture.db.start_turn(chat, {}, [])
            receipt = dict(
                path=str(source.relative_to(ws)),
                sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                kind="compile",
                success=True,
            )
            fixture.db.add_message(chat, "assistant", "ok", {"build_checks": [receipt]}, turn)
            fixture.db.finish_turn(turn, "complete")
            with sync_playwright() as p:
                browser = p.chromium.launch()
                for width, height in [(1366, 860), (320, 640)]:
                    page = browser.new_page(
                        viewport=dict(width=width, height=height),
                        permissions=["clipboard-read", "clipboard-write"],
                    )
                    check(page, fixture, narrow=width < 600)
                    if width < 600:
                        check_delivery(page, fixture)
                    page.close()
                for width, height in [(1366, 860), (320, 640)]:
                    page = browser.new_page(viewport=dict(width=width, height=height))
                    check_many(page, fixture)
                    page.close()
                check_starter(browser)
                browser.close()
        finally:
            fixture.tearDown()
            fixture.doCleanups()
    print("My builds verified on desktop and mobile with a temporary workspace.")


if __name__ == "__main__":
    main()
