"""Check Home, desktop controls, and project handoff without contacting any host tools."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

from jarvis import desktop_hub

PASSWORD = "only-a-synthetic-test"
LINK = "https://guest.example.invalid"
MESSAGE = "Ephemeral guest <img src='not-an-image'> & text"
REPLY = "<b>Plain example answer</b>"
QUERY = "Synthetic <i>query</i>"
ENTRIES = {"mod": "Builds/SampleMod/HelloMod.java", "scene": "Dusk-Grove-7e57abcd/Grove.obj"}


class DesktopStub:
    def __init__(self, fixture):
        self.fixture = fixture
        self.calls = []
        self.errors = []
        self.loaded = 0
        self.active = self.ready = self.fail_next = False

    def handle(self, route):
        request = route.request
        if not request.url.startswith(self.fixture.server.origin + "/"):
            self.errors.append("Unexpected external request")
            route.abort()
            return
        path = urlsplit(request.url).path
        if path == "/hub_controls.js":
            self.loaded += 1
        if path == "/api/agents":
            return route.fulfill(json={"agents": [], "job": None})
        if path == "/api/model-state":
            return route.fulfill(json={"active": False, "idle": None, "loading": None})
        if path in ("/api/model-load", "/api/model-unload", "/api/chat"):
            self.errors.append("Unexpected model action " + path)
            return route.abort()
        if not path.startswith("/api/desktop/"):
            return route.continue_()

        action = path.removeprefix("/api/desktop/")
        if request.method != "POST" or request.url != self.fixture.server.origin + path:
            self.errors.append("Expected exact POST route")
            return route.abort()
        if request.headers.get("authorization") != "Bearer " + self.fixture.app.token:
            self.errors.append("Missing owner authorization")
        body = request.post_data_json
        self.calls.append((action, body))
        if self.fail_next:
            self.fail_next = False
            return route.fulfill(status=400, json={"error": "Mock service unavailable"})
        if action == "password":
            self.ready = True
        elif action == "start":
            self.active = True
        elif action == "stop":
            self.active = False
        elif action in ("copy-password", "ask", "blender"):
            return route.fulfill(json={"ok": True})
        elif action == "sessions":
            return route.fulfill(
                json={
                    "sessions": [
                        {
                            "id": "1234567890abcdef",
                            "model": "parallel",
                            "status": "Ready",
                            "age_s": 6,
                            "messages": [
                                {"role": "user", "content": MESSAGE, "query": QUERY},
                                {"role": "assistant", "content": REPLY},
                            ],
                        }
                    ]
                }
            )
        elif action == "kits":
            return route.fulfill(json={"mod": True, "scene": True, "blender": True})
        elif action == "kit" and body.get("kind") in ENTRIES:
            entry = ENTRIES[body["kind"]]
            target = self.fixture.workspace / entry
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("o test" if entry.endswith(".obj") else "class HelloMod {}")
            return route.fulfill(json={"entry": entry, "folder": str(Path(entry).parent)})
        elif action == "scene-export" and body.get("folder") == "Dusk-Grove-7e57abcd":
            entry = "Export-Grove-01234567/Grove." + body["preset"]
            target = self.fixture.workspace / entry
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(b"stub binary")
            return route.fulfill(json={"entry": entry, "objects": 1, "triangles": 128, "size": 11})
        elif action != "status":
            self.errors.append("Unexpected desktop action " + action)
            return route.abort()
        return route.fulfill(
            json={
                "state": "active" if self.active else "inactive",
                "password_set": self.ready,
                "url": LINK if self.active else "",
                "permanent": self.active,
                "problem": "",
            }
        )


def find(page, query, label):
    page.keyboard.press("Control+k")
    field = page.locator("#quick-dialog input")
    field.fill(query)
    expect(page.locator("#quick-options [aria-selected=true]")).to_contain_text(label)
    field.press("Enter")
    expect(page.locator("#hub-title")).to_have_text(label)
    expect(page.locator("#desktop-hub")).to_be_visible()


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    for panel in page.locator("#desktop-hub:visible, #home-dialog:visible").all():
        assert panel.evaluate("d => d.scrollWidth <= d.clientWidth + 1"), panel.get_attribute("id")


def cleared(page):
    expect(page.locator("#desktop-hub .hub-message")).to_have_count(0)
    saved = page.evaluate("JSON.stringify([localStorage,sessionStorage,document.body.textContent])")
    for text in (MESSAGE, REPLY, QUERY, PASSWORD):
        assert text not in saved


def sharing(page, stub):
    panel = page.locator("#desktop-hub")
    page.locator("#home-server").click()
    expect(panel).to_contain_text("Sharing is off")
    assert stub.loaded == 1 and stub.calls == [("status", {})]
    expect(page.locator("#hub-start")).to_have_count(0)
    page.locator("#hub-change").click()
    for selector in ("#hub-password", "#hub-repeat"):
        expect(page.locator(selector)).to_have_attribute("type", "password")
    page.locator("#hub-password").fill("short")
    page.locator("#hub-save").click()
    expect(page.locator("#hub-status")).to_contain_text("without spaces")
    page.locator("#hub-password").fill(PASSWORD)
    page.locator("#hub-repeat").fill(PASSWORD + "1")
    page.locator("#hub-save").click()
    expect(panel).to_contain_text("do not match")
    assert stub.calls == [("status", {})]
    page.locator("#hub-repeat").fill(PASSWORD)
    page.locator("#hub-save").click()
    expect(panel).to_contain_text("Password saved")
    expect(page.locator("#hub-password")).to_have_count(0)
    assert stub.calls[-1] == ("password", {"password": PASSWORD})
    page.locator("#hub-copy-password").click()
    expect(page.locator("#hub-status")).to_contain_text("Confirm on the laptop")
    assert stub.calls[-1] == ("copy-password", {})
    cleared(page)
    fits(page)
    page.locator("#hub-start").click()
    expect(panel).to_contain_text("Start public sharing?")
    assert not stub.active
    page.locator("#hub-confirm").click()
    expect(panel).to_contain_text("Sharing is on")
    expect(page.locator("#hub-link")).to_have_text(LINK)
    expect(page.locator("#hub-change")).to_have_count(0)
    assert stub.calls[-1] == ("start", {})
    page.locator("#hub-sessions").click()
    expect(panel.locator(".hub-message")).to_have_text([MESSAGE, REPLY])
    expect(panel).to_contain_text(QUERY)
    expect(panel.locator(".hub-sessions img, .hub-sessions b, .hub-sessions i")).to_have_count(0)
    assert stub.calls[-1] == ("sessions", {})
    fits(page)
    page.locator("#hub-back").click()
    expect(panel).to_contain_text("Sharing is on")
    cleared(page)
    page.locator("#hub-sessions").click()
    expect(panel).to_contain_text(MESSAGE)
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    cleared(page)
    find(page, "guest password", "Share with friends")
    page.clock.install()
    page.locator("#hub-sessions").click()
    expect(panel).to_contain_text(MESSAGE)
    page.clock.fast_forward(60_100)
    expect(panel).to_contain_text("Sharing is on")
    cleared(page)
    page.locator("#hub-stop").click()
    expect(panel).to_contain_text("Disconnect all guests?")
    assert stub.active
    page.locator("#hub-confirm").click()
    expect(panel).to_contain_text("Sharing is off")
    assert stub.calls[-1] == ("stop", {})
    page.locator("#hub-close").click()


def projects(page, stub):
    panel = page.locator("#desktop-hub")
    page.locator("#home-ask").click()
    expect(panel).to_contain_text("Super + Alt + J")
    page.locator("#hub-launch").click()
    expect(panel).to_contain_text("Look for Ask JARVIS")
    assert stub.calls[-1] == ("ask", {})
    page.locator("#hub-close").click()
    page.locator("#home-kits").click()
    expect(panel).to_contain_text("Minecraft mod")
    expect(panel).to_contain_text("3D scene")
    assert stub.calls[-1] == ("kits", {})
    fits(page)
    page.locator("#hub-mod").click()
    expect(panel).to_contain_text(ENTRIES["mod"])
    assert stub.calls[-1] == ("kit", {"kind": "mod"})
    page.locator("#hub-continue").click()
    expect(panel).to_be_hidden()
    draft = page.locator("#prompt")
    expect(draft).to_be_visible()
    assert draft.input_value().startswith("/build ")
    assert ENTRIES["mod"] in draft.input_value()
    draft.fill("My unsent project")
    find(page, "Blender", "Start a project")
    page.locator("#hub-scene").click()
    expect(panel).to_contain_text(ENTRIES["scene"])
    assert stub.calls[-1] == ("kit", {"kind": "scene"})
    page.locator("#hub-blender").click()
    expect(panel).to_contain_text("Opening Blender")
    assert stub.calls[-1] == ("blender", {})
    page.locator("#hub-continue").click()
    expect(panel).to_contain_text("already has a draft")
    expect(draft).to_have_value("My unsent project")
    page.locator("#hub-builds").click()
    shelf = page.locator("#build-shelf")
    expect(shelf.locator(".shelf-saved")).to_contain_text("Grove.obj")
    expect(shelf).to_contain_text("HelloMod.java")
    shelf.get_by_role("button", name="Export 3D model").click()
    expect(panel).to_be_visible()
    expect(page.locator("#hub-scene-preset")).to_have_value("glb")
    expect(page.locator("#hub-scene-source")).to_have_value("scene")
    page.locator("#hub-scene-preset").select_option("stl")
    page.locator("#hub-scene-source").select_option("mesh")
    expect(panel).to_contain_text("slicer")
    fits(page)
    stub.fail_next = True
    page.locator("#hub-scene-export").click()
    expect(panel).to_contain_text("Mock service unavailable")
    page.locator("#hub-scene-export").click()
    expect(panel).to_contain_text("128 triangles")
    assert stub.calls[-1] == (
        "scene-export",
        {"folder": "Dusk-Grove-7e57abcd", "source": "mesh", "preset": "stl"},
    )
    fits(page)
    page.locator("#hub-again").click()
    page.locator("#hub-scene-export").click()
    expect(panel).to_contain_text("Grove.glb")
    page.locator("#hub-result").click()
    expect(shelf.locator(".shelf-saved")).to_contain_text("Grove.glb")
    expect(
        shelf.locator(".shelf-saved").get_by_role("button", name="Preview source")
    ).to_have_count(0)
    fits(page)
    shelf.get_by_role("button", name="Close").click()
    expect(draft).to_have_value("My unsent project")
    find(page, "email", "Ask anywhere")
    page.locator("#hub-close").click()
    expect(draft).to_have_value("My unsent project")


def check(browser, width, height):
    fixture = WebTests()
    fixture.setUp()
    page = browser.new_page(viewport={"width": width, "height": height}, has_touch=width < 500)
    stub = DesktopStub(fixture)
    page.route("**/*", stub.handle)
    page.on("pageerror", lambda error: stub.errors.append(str(error)))
    page.set_default_timeout(5000)
    try:
        page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
        for tool in ("ask", "server", "create", "kits", "build", "builds", "mods"):
            expect(page.locator("#home-" + tool)).to_be_visible()
        assert not stub.errors, stub.errors
        assert not stub.calls and not stub.loaded
        fits(page)
        page.locator("#home-builds").click()
        expect(page.locator("#build-shelf")).to_be_visible()
        page.locator("#build-shelf").get_by_role("button", name="Close", exact=True).click()
        expect(page.locator("#build-shelf")).to_have_count(0)
        assert not stub.calls and not stub.loaded
        sharing(page, stub)
        projects(page, stub)
        assert stub.loaded == 1 and not stub.errors, stub.errors
        for query, title, result in (
            ("guest password", "Share with friends", "Sharing is off"),
            ("Blender", "Start a project", "Minecraft mod"),
        ):
            stub.fail_next = True
            find(page, query, title)
            expect(page.locator("#hub-status")).to_contain_text("Mock service unavailable")
            page.locator("#hub-retry").click()
            expect(page.locator("#desktop-hub")).to_contain_text(result)
            page.locator("#hub-close").click()
        assert not stub.errors, stub.errors
        print(f"Home and desktop controls passed at {width} × {height}")
    finally:
        page.close()
        fixture.tearDown()
        fixture.doCleanups()


if __name__ == "__main__":
    cache = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, HOME=home, PLAYWRIGHT_BROWSERS_PATH=cache),
        patch.object(desktop_hub, "route", side_effect=lambda _, method, path: False) as backend,
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        try:
            for size in ((1366, 820), (390, 844), (320, 640)):
                check(browser, *size)
            assert not any(
                call.args[-1].startswith("/api/desktop/") for call in backend.call_args_list
            )
        finally:
            browser.close()
