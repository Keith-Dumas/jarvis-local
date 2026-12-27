"""Check workspace navigation and preserved workflows on a disposable library."""

import json
import re
import tempfile
import threading
import time
import traceback
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import open_section, open_workspace

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.retrieval import Retriever
from jarvis.streaming import Cancelled
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


class Provider:
    """A cancellable fake stream and one exact-action write for shell checks."""

    def __init__(self):
        self.calls = []

    def models(self):
        return ["qwen3.5:4b", "jarvis-fast:latest"]

    def embed(self, model, texts):
        return [[1.0, 0.0] for _ in texts]

    def chat_stream(self, model, messages, tools=None, cancel=None):
        self.calls.append(json.loads(json.dumps(messages)))
        prompt = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        if messages[-1]["role"] == "tool":
            yield {"message": {"content": "Synthetic tool result received."}, "done": True}
        elif prompt == "Synthetic slow response":
            yield {"message": {"content": "Synthetic stream started."}}
            while not cancel.wait(0.05):
                pass
            raise Cancelled("Synthetic response cancelled")
        elif prompt == "Write the synthetic shell note":
            yield {
                "message": {
                    "tool_calls": [
                        {
                            "function": {
                                "name": "write_file",
                                "arguments": {
                                    "path": "shell-approved.txt",
                                    "content": "Synthetic exact-action note",
                                },
                            }
                        }
                    ]
                },
                "done": True,
            }
        else:
            labels = re.findall(r"\[(K[0-9a-f]{16})\]", messages[0]["content"])
            answer = "Cedar uses SQLite. <img src=x onerror=alert(1)>"
            answer += " " + " ".join("[" + label + "]" for label in labels)
            yield {"message": {"content": answer}, "done": True}


def main():
    output = Path(__file__).resolve().parents[1] / "dist"
    output.mkdir(exist_ok=True)
    report = {
        "synthetic_data_only": True,
        "fake_model": True,
        "real_library_access": False,
        "checks": {},
        "reflow": [],
        "screenshots": [],
        "javascript_errors": [],
    }
    stage = "fixture"
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = Settings(
            root,
            root / "workspace",
            root / "db.sqlite3",
            "http://unused",
            "qwen3.5:4b",
            "test",
            4,
            20,
            import_watch=False,
        )
        settings.initialize()
        db, provider = Database(settings.database), Provider()
        retriever = Retriever(db, provider, "test")
        agent = JarvisAgent(
            settings, db, provider, retriever, ToolExecutor(settings.workspace, db, retriever)
        )
        imports = ImportService(settings, db)
        source = root / "cedar.txt"
        quote = "Cedar uses SQLite. Review evidence before saving personal facts."
        source.write_text(quote)
        batch = imports.import_path(source)
        record = imports.store.records(import_id=batch["id"])["records"][0]["id"]
        imports.store.propose("projects.cedar", "Review Cedar evidence", record, quote)
        db.upsert_memory("preferred_editor", "Vim", "synthetic_test")
        app = WebApp(agent, "synthetic-shell-token-" * 3)
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = None
        page = None
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.set_default_timeout(10000)
                page.on("pageerror", lambda error: report["javascript_errors"].append(str(error)))
                stage = "default_home"
                page.goto(server.origin + "/#token=" + app.token)
                expect(page.locator("#shell")).to_be_visible()
                expect(page.locator("#view-label")).to_have_text("Home")
                expect(page.locator("#home-content")).to_contain_text("Personal memory")
                assert "token" not in page.url
                assert page.request.get(server.origin + "/api/dashboard").status == 403
                report["checks"][stage] = True

                views = ("home", "chat", "library", "projects", "memory", "activity", "settings")

                def navigate(view):
                    open_workspace(page, view)
                    expect(page.locator("#view-label")).to_have_text(view.title())

                def cycle_focus(selector):
                    count = page.locator(selector).evaluate(
                        """el=>Array.from(el.querySelectorAll(
                            'button:not(:disabled),a[href],input:not(:disabled),'
                            +'textarea:not(:disabled),select:not(:disabled),summary,'
                            +'[tabindex]:not([tabindex="-1"])'
                        )).filter(item=>item.checkVisibility()).length"""
                    )
                    assert count >= 2
                    for key in ("Tab", "Shift+Tab"):
                        for _ in range(count + 2):
                            page.keyboard.press(key)
                            assert page.locator(selector).evaluate(
                                "el=>el.contains(document.activeElement)"
                            ), (
                                selector,
                                key,
                                page.evaluate(
                                    "({tag:document.activeElement.tagName,id:document.activeElement.id})"
                                ),
                            )

                stage = "lazy_profile_preserves_early_workspace_and_subview_choice"
                headers = {"Authorization": "Bearer " + app.token}
                status = page.request.get(server.origin + "/api/status", headers=headers).json()
                snapshot = page.request.get(
                    server.origin + "/api/memory-snapshot", headers=headers
                ).json()
                boot_status, boot_memories = [], []
                page.route("**/api/status", lambda route: boot_status.append(route))
                page.route("**/api/memory-snapshot", lambda route: boot_memories.append(route))
                page.reload()
                page.wait_for_function("()=>typeof initializeWorkspace==='function'")
                assert page.evaluate("()=>workspaceReady") is False
                deadline = time.monotonic() + 5
                while not boot_status and time.monotonic() < deadline:
                    page.wait_for_timeout(10)
                assert len(boot_status) == 1
                boot_status[0].fulfill(
                    status=200, content_type="application/json", body=json.dumps(status)
                )
                expect(page.locator("#shell")).to_be_visible()
                expect(page.locator("#home-content .home-metrics")).to_be_visible()
                assert not boot_memories
                assert page.evaluate("()=>workspaceReady")
                navigate("memory")
                deadline = time.monotonic() + 5
                while not boot_memories and time.monotonic() < deadline:
                    page.wait_for_timeout(10)
                assert len(boot_memories) == 1
                expect(page.locator("#memory-form button")).to_be_disabled()
                page.locator("#memory-tab-accounts").click()
                page.locator("#author-filter").fill("Unsubmitted early account filter")
                boot_memories[0].fulfill(
                    status=200, content_type="application/json", body=json.dumps(snapshot)
                )
                page.wait_for_function("()=>!memoryLoading")
                expect(page.locator("#view-label")).to_have_text("Memory")
                expect(page.locator("#memory-tab-accounts")).to_have_attribute(
                    "aria-selected", "true"
                )
                expect(page.locator("#memory-section-accounts")).to_be_visible()
                expect(page.locator("#author-filter")).to_have_value(
                    "Unsubmitted early account filter"
                )
                page.unroute("**/api/status")
                page.unroute("**/api/memory-snapshot")
                page.locator("#memory-tab-approved").click()
                report["checks"][stage] = True

                stage = "navigation_and_single_dom"
                for view in views:
                    navigate(view)
                    expect(page.locator(f'#workspace-nav [data-view="{view}"]')).to_have_attribute(
                        "aria-current", "page"
                    )
                    expect(page.locator("#view-label")).to_be_focused()
                    expect(page.locator("main:visible")).to_have_count(1)
                for element in ("memory", "memory-form", "imports", "audit", "composer"):
                    expect(page.locator("#" + element)).to_have_count(1)
                report["checks"][stage] = True

                stage = "chat_and_memory_drafts_survive_navigation"
                navigate("chat")
                page.locator("#prompt").fill("Synthetic unsent conversation draft")
                navigate("memory")
                page.locator("#memory-key").fill("preferences.synthetic_draft")
                page.locator("#memory-value").fill("This is an unsaved memory draft.")
                memory_form = page.locator("#memory-form").element_handle()
                navigate("library")
                expect(page.locator("#record-browser")).to_have_attribute("open", "")
                page.locator("#library-narrow > summary").click()
                page.locator("#record-query").fill("Synthetic library filter")
                navigate("home")
                navigate("chat")
                expect(page.locator("#prompt")).to_have_value("Synthetic unsent conversation draft")
                navigate("memory")
                assert memory_form.evaluate("el=>el===document.getElementById('memory-form')")
                expect(page.locator("#memory-key")).to_have_value("preferences.synthetic_draft")
                expect(page.locator("#memory-value")).to_have_value(
                    "This is an unsaved memory draft."
                )
                navigate("library")
                expect(page.locator("#record-query")).to_have_value("Synthetic library filter")
                assert len(db.list_memories()) == 1
                report["checks"][stage] = True

                stage = "memory_validation_error_visible_in_workspace"
                navigate("memory")
                page.locator("#memory-key").fill("   ")
                page.locator("#memory-value").fill("Rejected synthetic memory value")
                page.locator("#memory-form").get_by_role(
                    "button", name="Save memory", exact=True
                ).click()
                expect(page.locator("#workspace-notice")).to_be_visible()
                expect(page.locator("#workspace-notice")).to_have_text(
                    "Memory name must contain 1–120 characters"
                )
                assert len(db.list_memories()) == 1
                expect(page.locator("#memory-key")).to_have_value("   ")
                expect(page.locator("#memory-value")).to_have_value(
                    "Rejected synthetic memory value"
                )
                navigate("home")
                expect(page.locator("#workspace-notice")).to_be_empty()
                navigate("memory")
                page.locator("#memory-key").fill("preferences.synthetic_draft")
                page.locator("#memory-value").fill("This is an unsaved memory draft.")
                report["checks"][stage] = True

                stage = "browser_back"
                navigate("home")
                navigate("memory")
                page.go_back()
                expect(page.locator("#view-label")).to_have_text("Home")
                page.go_forward()
                expect(page.locator("#view-label")).to_have_text("Memory")
                expect(page.locator("#memory-value")).to_have_value(
                    "This is an unsaved memory draft."
                )
                report["checks"][stage] = True

                stage = "pending_proposal_draft_survives_navigation"
                navigate("memory")
                page.locator("#memory-tab-review").click()
                card = page.locator("[data-proposal-id]").first
                card.get_by_role("button", name="Edit suggestion", exact=True).click()
                wording = "Keep the synthetic Cedar evidence review explicit."
                card.get_by_role("textbox", name="Suggested wording").fill(wording)
                navigate("home")
                navigate("library")
                navigate("memory")
                page.locator("#memory-tab-review").click()
                expect(card.get_by_role("textbox", name="Suggested wording")).to_have_value(wording)
                expect(card.get_by_role("button", name="Save memory", exact=True)).to_be_disabled()
                assert imports.store.proposals()[0]["value"] == "Review Cedar evidence"
                card.get_by_role("button", name="Cancel", exact=True).click()
                report["checks"][stage] = True

                stage = "inline_workspace_filter_preservation"
                navigate("library")
                open_section(page, "library", "search")
                expect(page.locator("#continuity-search")).to_be_visible()
                page.locator("#knowledge-query").fill("Synthetic retained search filter")
                navigate("memory")
                page.locator("#memory-tab-approved").click()
                correction = page.get_by_role(
                    "textbox", name="Correct preferred_editor", exact=True
                )
                correction.fill("Unsaved synthetic profile correction")
                navigate("home")
                navigate("library")
                open_section(page, "library", "search")
                expect(page.locator("#knowledge-query")).to_have_value(
                    "Synthetic retained search filter"
                )
                navigate("memory")
                page.locator("#memory-tab-approved").click()
                expect(correction).to_have_value("Unsaved synthetic profile correction")
                assert db.list_memories()[0]["value"] == "Vim"
                navigate("library")
                open_section(page, "library", "images")
                expect(page.locator("#ocr-dialog")).to_be_visible()
                page.locator("#ocr-query").fill("Synthetic page filter")
                page.locator("#ocr-close").click()
                navigate("home")
                navigate("library")
                open_section(page, "library", "images")
                expect(page.locator("#ocr-query")).to_have_value("Synthetic page filter")
                page.locator("#ocr-close").click()
                report["checks"][stage] = True

                stage = "profile_failure_visible_in_workspace"
                navigate("home")
                page.route(
                    "**/api/memory-snapshot",
                    lambda route: route.fulfill(
                        status=500,
                        content_type="application/json",
                        body=json.dumps({"error": "Synthetic reviewed-profile loading failure"}),
                    ),
                )
                navigate("memory")
                page.locator("#memory-tab-approved").click()
                expect(page.locator("#memory-view")).to_be_visible()
                expect(page.locator("#workspace-notice")).to_have_text(
                    "Synthetic reviewed-profile loading failure"
                )
                expect(correction).to_have_value("Unsaved synthetic profile correction")
                page.unroute("**/api/memory-snapshot")
                report["checks"][stage] = True

                stage = "inline_projects_and_models"
                navigate("projects")
                expect(page.locator("#projects-dialog")).to_be_visible()
                page.locator("#project-new-name").fill("Unsaved synthetic project")
                navigate("home")
                navigate("projects")
                expect(page.locator("#project-new-name")).to_have_value("Unsaved synthetic project")
                with db.connect() as connection:
                    assert connection.execute("SELECT count(*) FROM projects").fetchone()[0] == 0
                navigate("settings")
                expect(page.locator("#settings-paths")).to_contain_text(str(settings.inbox))
                open_section(page, "settings", "models")
                expect(page.locator("#models-dialog")).to_be_visible()
                for profile in ("Fast", "Balanced", "Heavy"):
                    expect(page.locator("#models-dialog")).to_contain_text(profile)
                report["checks"][stage] = True

                stage = "new_chat_and_direct_memory"
                navigate("home")
                page.locator("#new-chat").click()
                expect(page.locator("#view-label")).to_have_text("Chat")
                expect(page.locator("#prompt")).to_be_focused()
                before = len(provider.calls)
                page.locator("#prompt").fill("What editor do I prefer?")
                page.locator("#send").click()
                expect(page.locator("#messages .assistant .message-body").last).to_contain_text(
                    "Vim"
                )
                expect(page.locator("#send")).to_be_enabled()
                assert len(provider.calls) == before
                expect(page.locator("#route")).to_contain_text("Approved memory")
                page.locator(".answer-evidence-button").last.click()
                expect(page.locator("#answer-evidence-dialog")).to_contain_text(
                    "Personal memory snapshot"
                )
                expect(page.locator("#answer-evidence-dialog")).to_contain_text("Vim")
                page.locator("#answer-evidence-dialog").get_by_role(
                    "button", name="Close", exact=True
                ).click()
                report["checks"][stage] = True

                stage = "generation_blocks_navigation_and_stop_recovers"
                # Click before the chat POST returns. The later routing event
                # must not clear the explanation for the blocked navigation.
                delayed_chat = []
                page.route("**/api/chat", lambda route: delayed_chat.append(route))
                page.locator("#prompt").fill("Synthetic slow response")
                with page.expect_request("**/api/chat"):
                    page.locator("#send").click()
                page.locator('#workspace-nav [data-view="activity"]').click()
                expect(page.locator("#notice")).to_contain_text("Finish or stop")
                delayed_chat.pop().continue_()
                page.unroute("**/api/chat")
                expect(page.locator("#messages")).to_contain_text("Synthetic stream started.")
                expect(page.locator("#notice")).to_contain_text("Finish or stop")
                page.locator('#workspace-nav [data-view="home"]').click()
                expect(page.locator("#view-label")).to_have_text("Chat")
                expect(page.locator("#notice")).to_have_text(
                    "Finish or stop the current turn before changing views."
                )
                # Emergency guidance remains accessible while a normal chat owns the model.
                current_job = page.evaluate("state.job")
                with (
                    patch("jarvis.defense_signals.collect", return_value={}),
                    patch(
                        "jarvis.defense_network.status",
                        return_value={"enabled": None, "permitted": False},
                    ),
                    patch("jarvis.agents.qwen4.assets", return_value=True),
                    patch.object(app.team, "start") as dispatch,
                ):
                    page.locator("#security-emergency").click()
                    expect(page.locator("#sec-first")).to_be_visible()
                    expect(page.locator("#sec-ai-state")).to_contain_text("Another chat")
                    assert page.evaluate("state.job") == current_job
                    page.locator("#active-turn").click()
                    expect(page.locator("#view-label")).to_have_text("Chat")
                    dispatch.assert_not_called()
                report["checks"]["emergency_preserves_active_chat"] = True
                page.locator("#stop").click()
                expect(page.locator("#send")).to_be_enabled()
                assert (
                    db.transcript(page.evaluate("state.conversation"))["turns"][-1]["status"]
                    == "cancelled"
                )
                navigate("home")
                navigate("chat")
                report["checks"][stage] = True

                stage = "approval_owner_survives_blocked_navigation"
                page.locator("#prompt").fill("Write the synthetic shell note")
                page.locator("#send").click()
                expect(page.locator("#approval")).to_be_visible()
                pending = page.evaluate("({job:state.job, approval:state.approval})")
                page.locator("#security-emergency").click()
                expect(page.locator("#approval")).to_be_visible()
                expect(page.locator("#security-view")).to_be_hidden()
                assert page.evaluate("({job:state.job, approval:state.approval})") == pending
                page.locator('#workspace-nav [data-view="projects"]').click()
                expect(page.locator("#view-label")).to_have_text("Chat")
                expect(page.locator("#approval")).to_be_visible()
                assert page.evaluate("({job:state.job, approval:state.approval})") == pending
                assert not (settings.workspace / "shell-approved.txt").exists()
                page.set_viewport_size({"width": 390, "height": 844})
                page.locator("#menu").click()
                expect(page.locator("#sidebar")).not_to_have_class(re.compile(r"\bopen\b"))
                expect(page.locator("#notice")).to_have_text(
                    "Finish or stop the current turn before opening navigation."
                )
                page.get_by_role("button", name="Conversation sources", exact=True).click()
                expect(page.locator("dialog.sources-sheet")).to_be_hidden()
                expect(page.locator("#notice")).to_have_text(
                    "Finish or stop the current turn before opening sources."
                )
                assert not page.locator(".workspace-shell").evaluate("el=>el.inert")
                expect(page.locator("#approval")).to_be_visible()
                assert page.evaluate("({job:state.job, approval:state.approval})") == pending
                page.set_viewport_size({"width": 1440, "height": 1000})
                page.locator("#deny").click()
                expect(page.locator("#send")).to_be_enabled()
                assert not (settings.workspace / "shell-approved.txt").exists()
                assert not app.approvals.pending
                report["checks"][stage] = True

                report["checks"]["active_approval_blocks_occluding_mobile_surfaces"] = True

                stage = "approval_and_activity_adapter"
                page.locator("#prompt").fill("Write the synthetic shell note")
                page.locator("#send").click()
                expect(page.locator("#approval")).to_be_visible()
                page.locator("#allow").click()
                expect(page.locator("#send")).to_be_enabled()
                assert (
                    settings.workspace / "shell-approved.txt"
                ).read_text() == "Synthetic exact-action note"
                navigate("activity")
                page.locator("#activity-tab-audit").click()
                expect(page.locator("#audit")).to_contain_text("write_file")
                report["checks"][stage] = True

                stage = "imported_answer_evidence"
                navigate("chat")
                # This is a local citation check. Auto web interprets "cite the source"
                # as a request for public research unless the user explicitly turns it off.
                web = page.locator("#chat-auto-web")
                expect(web).to_have_attribute("aria-pressed", "true")
                web.click()
                expect(web).to_have_attribute("aria-pressed", "false")
                page.locator("#prompt").fill("What does Cedar use? Cite the source.")
                expect(page.locator("#chat-web-preview")).to_be_hidden()
                page.locator("#send").click()
                expect(page.locator("#send")).to_be_enabled()
                expect(page.locator("#messages .assistant .message-body").last).to_contain_text(
                    "Cedar uses SQLite"
                )
                assert page.locator("#messages img").count() == 0
                page.locator(".answer-evidence-button").last.click()
                expect(page.locator("#answer-evidence-dialog")).to_contain_text("cedar.txt")
                expect(page.locator("#answer-evidence-dialog")).to_contain_text(quote)
                page.locator("#answer-evidence-dialog").get_by_role(
                    "button", name="Close", exact=True
                ).click()
                report["checks"][stage] = True

                stage = "shared_sources_escape_and_focus"
                source_button = page.get_by_role("button", name="Conversation sources", exact=True)
                source_button.click()
                expect(page.locator(".inspector")).to_be_visible()
                expect(page.locator("#context-close")).to_be_focused()
                page.keyboard.press("Escape")
                expect(page.locator(".inspector")).to_be_hidden()
                expect(source_button).to_be_focused()
                report["checks"][stage] = True

                stage = "mobile_sources_focus_and_resize_preserve_controller"
                source_button.click()
                page.locator("#search-query").fill("Unsent synthetic source filter")
                search_input = page.locator("#search-query").element_handle()
                page.set_viewport_size({"width": 390, "height": 844})
                expect(page.locator("dialog.sources-sheet")).to_be_visible()
                assert page.locator("dialog.sources-sheet").evaluate("el=>el.matches(':modal')")
                expect(page.locator("#context-close")).to_be_focused()
                cycle_focus("dialog.sources-sheet")
                expect(page.locator("#search-query")).to_have_value(
                    "Unsent synthetic source filter"
                )
                page.set_viewport_size({"width": 1440, "height": 1000})
                expect(page.locator("dialog.sources-sheet")).to_be_hidden()
                expect(page.locator(".content-area > .inspector")).to_be_visible()
                assert search_input.evaluate("el=>el===document.getElementById('search-query')")
                expect(page.locator("#search-query")).to_have_value(
                    "Unsent synthetic source filter"
                )
                page.set_viewport_size({"width": 768, "height": 900})
                expect(page.locator("dialog.sources-sheet")).to_be_visible()
                page.keyboard.press("Escape")
                expect(page.locator("dialog.sources-sheet")).to_be_hidden()
                expect(source_button).to_be_focused()
                page.set_viewport_size({"width": 1440, "height": 1000})
                report["checks"][stage] = True

                stage = "out_of_order_home_requests_keep_newest_state"
                navigate("home")
                baseline = page.request.get(
                    server.origin + "/api/dashboard",
                    headers={"Authorization": "Bearer " + app.token},
                ).json()
                dashboard_routes = []
                page.route("**/api/dashboard", lambda route: dashboard_routes.append(route))

                def await_routes(count):
                    deadline = time.monotonic() + 5
                    while len(dashboard_routes) < count and time.monotonic() < deadline:
                        page.wait_for_timeout(20)
                    assert len(dashboard_routes) == count

                def dashboard_with_count(count):
                    data = json.loads(json.dumps(baseline))
                    data["memory"]["approved"] = count
                    return json.dumps(data)

                approved_count = (
                    page.locator("#home-content")
                    .get_by_text(re.compile(r"^approved facts?$"))
                    .locator("..")
                    .locator("strong")
                )
                page.evaluate("()=>{window.shellOldHome=refreshHome();}")
                await_routes(1)
                page.evaluate("()=>{window.shellNewHome=refreshHome();}")
                await_routes(2)
                dashboard_routes[1].fulfill(
                    status=200, content_type="application/json", body=dashboard_with_count(942)
                )
                page.evaluate("()=>window.shellNewHome")
                expect(approved_count).to_have_text("942")
                dashboard_routes[0].fulfill(
                    status=200, content_type="application/json", body=dashboard_with_count(731)
                )
                page.evaluate("()=>window.shellOldHome")
                expect(approved_count).to_have_text("942")
                # An older failure must also yield to the newer successful request.
                page.evaluate("()=>{window.shellOldHome=refreshHome();}")
                await_routes(3)
                page.evaluate("()=>{window.shellNewHome=refreshHome();}")
                await_routes(4)
                dashboard_routes[3].fulfill(
                    status=200, content_type="application/json", body=dashboard_with_count(953)
                )
                page.evaluate("()=>window.shellNewHome")
                dashboard_routes[2].fulfill(
                    status=500,
                    content_type="application/json",
                    body=json.dumps({"error": "Synthetic stale overview failure"}),
                )
                page.evaluate("()=>window.shellOldHome")
                expect(approved_count).to_have_text("953")
                expect(page.locator("#home-dialog .notice")).not_to_contain_text("stale overview")
                page.unroute("**/api/dashboard")
                page.evaluate("()=>refreshHome()")
                expect(approved_count).to_have_text("1")
                assert len(db.list_memories()) == 1
                report["checks"][stage] = True

                stage = "theme_and_all_view_reflow"
                for theme in ("dark", "light"):
                    if page.locator("html").get_attribute("data-theme") != theme:
                        page.locator("#theme-toggle").click()
                    expect(page.locator("html")).to_have_attribute("data-theme", theme)
                    for width in (320, 390, 768, 1440):
                        page.set_viewport_size({"width": width, "height": 900})
                        for view in views:
                            report["reflow_context"] = {
                                "theme": theme,
                                "width": width,
                                "view": view,
                            }
                            navigate(view)
                            dimensions = page.evaluate(
                                """()=>({width:innerWidth,
                                    page:document.documentElement.scrollWidth,
                                    shell:document.getElementById('shell').scrollWidth})"""
                            )
                            assert dimensions["page"] <= width + 1, (theme, view, dimensions)
                            assert dimensions["shell"] <= width + 1, (theme, view, dimensions)
                            report["reflow"].append(
                                {"theme": theme, "width": width, "view": view, "passed": True}
                            )
                        navigate("home")
                        filename = f"jarvis-shell-{theme}-{width}.png"
                        page.screenshot(path=str(output / filename), full_page=True)
                        report["screenshots"].append(filename)
                del report["reflow_context"]
                report["checks"][stage] = True

                stage = "mobile_menu_keyboard_focus"
                page.set_viewport_size({"width": 390, "height": 844})
                expect(page.locator("#menu")).to_be_visible()
                page.locator("#menu").focus()
                page.keyboard.press("Enter")
                expect(page.locator("#sidebar")).to_have_class(re.compile(r"\bopen\b"))
                expect(page.locator("#sidebar")).to_have_attribute("role", "dialog")
                expect(page.locator("#sidebar")).to_have_attribute("aria-modal", "true")
                assert page.locator(".workspace-shell").evaluate("el=>el.inert")
                cycle_focus("#sidebar")
                page.keyboard.press("Escape")
                expect(page.locator("#sidebar")).not_to_have_class(re.compile(r"\bopen\b"))
                expect(page.locator("#menu")).to_be_focused()
                assert not page.locator(".workspace-shell").evaluate("el=>el.inert")
                page.keyboard.press("Enter")
                page.locator("#close-menu").click()
                expect(page.locator("#sidebar")).not_to_have_class(re.compile(r"\bopen\b"))
                expect(page.locator("#menu")).to_be_focused()
                page.keyboard.press("Enter")
                page.set_viewport_size({"width": 1440, "height": 1000})
                expect(page.locator("#sidebar")).not_to_have_class(re.compile(r"\bopen\b"))
                assert not page.locator(".workspace-shell").evaluate("el=>el.inert")
                assert page.locator("#sidebar").get_attribute("role") is None
                page.set_viewport_size({"width": 390, "height": 844})
                report["checks"][stage] = True

                stage = "theme_persistence_and_navigation_reload"
                page.reload()
                expect(page.locator("#shell")).to_be_visible()
                expect(page.locator("html")).to_have_attribute("data-theme", "light")
                expect(page.locator("#view-label")).to_have_text("Home")
                assert "token" not in page.url
                report["checks"][stage] = True
                assert not report["javascript_errors"], report["javascript_errors"]
                report["passed"] = True
                browser.close()
                browser = None
        except Exception as error:
            report["passed"] = False
            report["failed_stage"] = stage
            report["error"] = str(error)
            report["traceback"] = traceback.format_exc()
            raise
        finally:
            (output / "v096-shell-ui.json").write_text(json.dumps(report, indent=2) + "\n")
            server.shutdown()
            server.server_close()
            thread.join(2)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
