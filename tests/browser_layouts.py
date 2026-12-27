"""Keyboard, reflow and offline checks across the owner app. No live data or models."""

import os
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from browser_hub import DesktopStub
from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

VIEWS = (
    "home",
    "chat",
    "agents",
    "library",
    "settings",
    "projects",
    "memory",
    "learning",
    "activity",
    "security",
    "compute",
)
DRAFT = "Unsent synthetic note."


def navigate(page, view):
    """Follow the actual keyboard route, including the narrow navigation drawer."""
    sidebar = page.locator("#sidebar")
    if not sidebar.is_visible():
        page.locator("#menu").press("Enter")
        expect(sidebar).to_be_visible()
    target = page.locator(f'#workspace-nav [data-view="{view}"]')
    if not target.is_visible():
        page.locator("#workspace-more").press("Enter")
    expect(target).to_be_visible()
    target.press("Enter")
    expect(page.locator("#shell")).to_have_attribute("data-view", view)
    expect(page.locator(f"#{view}-view")).to_be_visible()
    expect(target).to_have_attribute("aria-current", "page")
    expect(page.locator("#view-label")).to_be_focused()
    expect(sidebar).not_to_have_attribute("aria-modal", "true")


def layout_issues(page, view):
    """Look past page overflow guards to catch buried controls and crushed transcripts."""
    return page.evaluate(
        """async view=>{
            await document.fonts.ready;
            await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
            const root=document.getElementById(view+'-view');
            const issues=[];
            for(const el of [document.documentElement,document.getElementById('shell'),root]){
                if(el.scrollWidth>el.clientWidth+1)issues.push((el.id||'viewport')+' overflows');
            }
            for(const button of root.querySelectorAll('button:not([disabled])')){
                if(!button.checkVisibility()||button.closest('[inert]'))continue;
                if(!button.textContent.trim()&&!button.ariaLabel&&!button.title&&
                  !button.getAttribute('aria-labelledby')){
                    issues.push('Unnamed button in '+(button.parentElement.id||button.parentElement.tagName));
                }
            }
            if(view==='chat'){
                const height=document.getElementById('messages').clientHeight;
                // Two readable lines and some breathing room, even on a short phone.
                if(height<64)issues.push('Transcript shrank to '+height+'px');
                for(const id of ['prompt','send','chat-tokens','open-model-chat','open-agents']){
                    const el=document.getElementById(id);
                    if(!el.checkVisibility()&&id!=='prompt'&&id!=='send')continue;
                    const {x,y,width,height}=el.getBoundingClientRect();
                    const top=document.elementFromPoint(x+width/2,y+height/2);
                    if(!top||!el.contains(top))issues.push(id+' covered or off screen');
                }
            }
            return issues;
        }""",
        view,
    )


def exercise(browser, fixture, width, height):
    stub = DesktopStub(fixture)
    health_available = False

    def intercept(route):
        request = route.request
        path = urlsplit(request.url).path
        if not request.url.startswith(fixture.server.origin + "/") or request.method != "GET":
            stub.errors.append("Unexpected write or non-fixture request")
            return route.abort()
        if path == "/api/health" and health_available:
            return route.fulfill(json={"worker_running": True, "warnings": []})
        if path.startswith(("/api/defense", "/api/health", "/api/runtime")):
            return route.fulfill(status=503, json={"error": "Unavailable in this fixture"})
        if path.startswith("/api/compute"):
            return route.fulfill(
                json={
                    "devices": [],
                    "stopped": False,
                    "rates": [],
                    "gpu_prep": [],
                    "trial": {"eligible": [], "state": "idle", "history": []},
                }
            )
        return stub.handle(route)

    with browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=width < 900,
        reduced_motion="reduce",
        service_workers="block",
    ) as context:
        page = context.new_page()
        page.set_default_timeout(6000)
        page.route("**/*", intercept)
        page.on("pageerror", lambda error: stub.errors.append(str(error)))
        page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
        expect(page.locator("#home-dialog")).to_be_visible()
        menu = page.locator("#menu")
        if menu.is_visible():
            menu.press("Enter")
            expect(page.locator("#sidebar")).to_have_attribute("aria-modal", "true")
            page.keyboard.press("Escape")
            expect(menu).to_be_focused()
            # A shortcut from a drawer must return focus to a visible control
            # after the dialog closes. The original button is now hidden.
            menu.press("Enter")
            page.locator("#workspace-more").press("Control+k")
            expect(page.locator("#quick-dialog input")).to_be_focused()
            page.keyboard.press("Escape")
            expect(page.locator("#sidebar")).to_be_hidden()
            expect(menu).to_be_focused()
        views = ("chat",) if height < 480 else VIEWS
        for view in views:
            navigate(page, view)
            if view == "chat":
                # Legacy model-state replies lack a default. No selection means
                # there is no loaded model, even if both names are missing.
                expect(page.locator("#model-power-status")).to_be_hidden()
                draft = page.locator("#prompt")
                draft.fill(DRAFT)
                draft.press("Control+k")
                search = page.locator("#quick-dialog input")
                expect(search).to_be_focused()
                search.fill("model")
                chosen = page.locator("#quick-options [aria-selected=true]")
                expect(chosen).to_have_count(1)
                first = chosen.get_attribute("id")
                search.press("ArrowDown")
                expect(chosen).not_to_have_attribute("id", first)
                search.press("Escape")
                expect(draft).to_be_focused()
                expect(draft).to_have_value(DRAFT)
            if view == "settings":
                for target in ("tokens", "models", "computers"):
                    page.locator(f'#settings-shortcuts [data-target="{target}"]').press("Enter")
                    expect(page.locator(f"#settings-tab-{target}")).to_be_focused()
                    expect(page.locator(f"#settings-section-{target}")).to_be_visible()
                page.go_back()
                expect(page.locator("#settings-section-models")).to_be_visible()
            if view == "activity":
                # A failed refresh must retire a previously usable toggle.
                activity = page.locator("#activity-view")
                unavailable = activity.get_by_role("button", name="Automatic imports unavailable")
                expect(unavailable).to_be_disabled()
                expect(activity.locator("#processing-scope")).not_to_contain_text("scope: Scope:")
                health_available = True
                refresh = activity.get_by_role("button", name="Refresh jobs", exact=True)
                refresh.press("Enter")
                expect(activity.locator("#health-status")).to_contain_text("worker running")
                health_available = False
                refresh.press("Enter")
                expect(unavailable).to_be_disabled()
            for error in layout_issues(page, view):
                stub.errors.append(f"{width}×{height} {view}: {error}")
        if len(views) > 1:
            navigate(page, "chat")
            expect(page.locator("#prompt")).to_have_value(DRAFT)
        assert not fixture.provider.received
        assert not stub.calls
        print(f"Checked {len(views)} views at {width} × {height}", flush=True)
    return stub.errors


def main():
    cache = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with ExitStack() as stack:
        home = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ, HOME=home, PLAYWRIGHT_BROWSERS_PATH=cache))
        for name in (
            "BackgroundJobs",
            "protection.Protection",
            "learning_web.LearningJobs",
            "InboxWatcher",
        ):
            stack.enter_context(patch(f"jarvis.web.{name}.start"))
        fixture = WebTests()
        fixture.setUp()
        stack.callback(fixture.doCleanups)
        stack.callback(fixture.tearDown)
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch()
        stack.callback(browser.close)
        issues = []
        for width, height in ((1366, 820), (390, 844), (320, 640), (844, 390), (568, 320)):
            issues.extend(exercise(browser, fixture, width, height))
        assert not issues, issues


if __name__ == "__main__":
    main()
