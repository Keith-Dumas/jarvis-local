"""Exercise independent fact drafts and workspace refreshes on a disposable library."""

import json
import tempfile
import threading
import time
import traceback
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.projects import ProjectService
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


class Provider:
    def models(self):
        return ["qwen3.5:4b"]


def main():
    output = Path(__file__).resolve().parents[1] / "dist"
    output.mkdir(exist_ok=True)
    report = {"synthetic_data_only": True, "checks": {}, "javascript_errors": []}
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
        db.upsert_memory("fact_a", "Original A", "synthetic_test")
        db.upsert_memory("fact_b", "Original B", "synthetic_test")
        projects = ProjectService(db)
        project_a, project_b = projects.create("Project A"), projects.create("Project B")
        source = root / "github.json"
        source.write_text(
            json.dumps([{"type": "user", "url": "https://github.com/fixture", "login": "fixture"}])
        )
        ImportService(settings, db).import_path(source)
        (settings.inbox / "waiting.txt").write_text("Waiting for explicit import")
        app = WebApp(agent, "synthetic-memory-workspace-token-" * 3)
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.on("pageerror", lambda error: report["javascript_errors"].append(str(error)))
                page.goto(server.origin + "/#token=" + app.token)
                expect(page.locator("#shell")).to_be_visible()

                def navigate(view):
                    button = page.locator(f'#workspace-nav [data-view="{view}"]')
                    if not button.is_visible():
                        page.locator("#menu").click()
                    button.click()
                    expect(page.locator("#view-label")).to_have_text(view.title())

                def fact(key):
                    return page.locator(f'[data-memory-key="{key}"]')

                stage = "inbox_action_opens_import_controls"
                expect(page.locator("#home-content")).to_contain_text("waiting.txt")
                page.get_by_role("button", name="Open imports", exact=True).click()
                expect(page.locator("#view-label")).to_have_text("Library")
                expect(page.locator("#library-tab-imports")).to_have_attribute(
                    "aria-selected", "true"
                )
                expect(page.locator("#import-file")).to_be_visible()
                report["checks"][stage] = True

                stage = "dirty_fact_does_not_hide_other_fact_deletion"
                navigate("memory")
                page.locator("#memory-tab-approved").click()
                draft = "Unsaved synthetic B correction"
                correction = page.get_by_role("textbox", name="Correct fact_b", exact=True)
                correction.fill(draft)
                editor = correction.element_handle()
                fact("fact_a").get_by_role("button", name="Delete", exact=True).click()
                expect(fact("fact_a")).to_have_count(0)
                expect(correction).to_have_value(draft)
                assert [memory["key"] for memory in db.list_memories()] == ["fact_b"]
                assert editor.evaluate(
                    "el=>el===document.querySelector('[aria-label=\"Correct fact_b\"]')"
                )
                report["checks"][stage] = True

                stage = "dirty_fact_does_not_hide_other_fact_save_or_creation"
                db.upsert_memory("fact_a", "Restored A", "synthetic_test")
                page.locator("#memory-tab-approved").click()
                fact("fact_a").get_by_role("textbox", name="Correct fact_a", exact=True).fill(
                    "Corrected A"
                )
                fact("fact_a").get_by_role("button", name="Save correction", exact=True).click()
                expect(fact("fact_a").locator("p").first).to_have_text("Corrected A")
                expect(correction).to_have_value(draft)
                page.locator("#memory-key").fill("fact_c")
                page.locator("#memory-value").fill("Created C")
                page.locator("#memory-form").get_by_role(
                    "button", name="Save memory", exact=True
                ).click()
                expect(fact("fact_c")).to_contain_text("Created C")
                expect(correction).to_have_value(draft)
                assert {memory["key"]: memory["value"] for memory in db.list_memories()} == {
                    "fact_a": "Corrected A",
                    "fact_b": "Original B",
                    "fact_c": "Created C",
                }
                report["checks"][stage] = True

                stage = "remote_deletion_retains_draft_without_live_save_controls"
                assert db.delete_memory("fact_b")
                page.locator("#memory-tab-approved").click()
                expect(fact("fact_b")).to_contain_text("This fact was removed elsewhere")
                expect(correction).to_have_value(draft)
                expect(
                    fact("fact_b").get_by_role("button", name="Save correction")
                ).to_be_disabled()
                expect(
                    fact("fact_b").get_by_role("button", name="Delete", exact=True)
                ).to_be_disabled()
                expect(
                    fact("fact_b").get_by_role("button", name="Cancel correction")
                ).to_be_enabled()
                page.screenshot(path=str(output / "v095-memory-independent-drafts.png"))
                fact("fact_b").get_by_role("button", name="Cancel correction", exact=True).click()
                expect(fact("fact_b")).to_have_count(0)
                assert {memory["key"] for memory in db.list_memories()} == {"fact_a", "fact_c"}
                report["checks"][stage] = True

                stage = "account_confirmation_updates_linked_accounts_immediately"
                page.locator("#memory-tab-accounts").click()
                expect(page.locator("#memory-identities")).to_contain_text("No linked")
                page.locator("#import-authors").get_by_role(
                    "button", name="This is me", exact=True
                ).click()
                expect(page.locator("#import-authors")).to_contain_text("Confirmed as your account")
                expect(page.locator("#memory-identities")).to_contain_text("github · fixture")
                report["checks"][stage] = True

                stage = "stale_continuity_failure_cannot_replace_newer_success"
                baseline = page.request.get(
                    server.origin + "/api/continuity/state",
                    headers={"Authorization": "Bearer " + app.token},
                ).json()
                routes = []
                page.route("**/api/continuity/state", lambda route: routes.append(route))

                def wait_routes(count):
                    deadline = time.monotonic() + 5
                    while len(routes) < count and time.monotonic() < deadline:
                        page.wait_for_timeout(10)
                    assert len(routes) == count, len(routes)

                for name, count in (("old", 1), ("new", 2)):
                    page.evaluate(
                        """name=>{window['memoryRefresh'+name]=refreshContinuity().catch(
                        error=>{continuityNotice.textContent=error.message;});}""",
                        name,
                    )
                    wait_routes(count)
                routes[1].fulfill(
                    status=200, content_type="application/json", body=json.dumps(baseline)
                )
                page.evaluate("()=>window.memoryRefreshnew")
                routes[0].fulfill(
                    status=500,
                    content_type="application/json",
                    body=json.dumps({"error": "Synthetic stale continuity failure"}),
                )
                page.evaluate("()=>window.memoryRefreshold")
                expect(page.locator("#continuity-notice")).not_to_contain_text("stale continuity")
                expect(page.locator("#memory-identities")).to_contain_text("github · fixture")
                page.unroute("**/api/continuity/state")
                report["checks"][stage] = True

                stage = "late_project_choice_refresh_preserves_current_selection"
                navigate("library")
                page.locator("#open-knowledge").click()
                page.locator("#library-options > summary").click()
                page.locator("#library-narrow > summary").click()
                page.locator(".record-filters > summary").click()
                expect(page.locator("#knowledge-project option")).to_have_count(3)
                expect(page.locator("#record-project_id option")).to_have_count(3)
                page.evaluate("()=>Promise.all([loadProjectChoices(),loadRecordProjects()])")
                page.locator("#knowledge-project").select_option(project_a)
                page.locator("#record-project_id").select_option(project_a)
                choices = page.request.get(
                    server.origin + "/api/projects/list",
                    headers={"Authorization": "Bearer " + app.token},
                ).json()
                routes = []
                page.route("**/api/projects/list", lambda route: routes.append(route))
                page.evaluate(
                    """()=>{window.memoryProjectRefresh=Promise.all(
                    [loadProjectChoices(),loadRecordProjects()]);}"""
                )
                wait_routes(2)
                page.locator("#knowledge-project").select_option(project_b)
                page.locator("#record-project_id").select_option(project_b)
                for route in routes:
                    route.fulfill(
                        status=200, content_type="application/json", body=json.dumps(choices)
                    )
                page.evaluate("()=>window.memoryProjectRefresh")
                expect(page.locator("#knowledge-project")).to_have_value(project_b)
                expect(page.locator("#record-project_id")).to_have_value(project_b)
                page.unroute("**/api/projects/list")
                report["checks"][stage] = True
                assert not report["javascript_errors"], report["javascript_errors"]
                report["passed"] = True
                browser.close()
        except Exception as error:
            report.update(passed=False, failed_stage=stage, error=str(error))
            report["traceback"] = traceback.format_exc()
            raise
        finally:
            (output / "memory-workspace-browser-verification.json").write_text(
                json.dumps(report, indent=2) + "\n"
            )
            server.shutdown()
            server.server_close()
            thread.join(2)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
