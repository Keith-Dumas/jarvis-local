"""Check Library and Memory paging against synthetic, disposable evidence only."""

import json
import re
import sys
import threading
import traceback
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_library_paging import LibraryFixture

from jarvis.web import LocalServer, WebApp


def main():
    output = Path(__file__).resolve().parents[1] / "dist"
    output.mkdir(exist_ok=True)
    report = {
        "synthetic_data_only": True,
        "fake_model": True,
        "real_library_access": False,
        "fixture_counts": {
            "stored_records": 126,
            "current_records": 124,
            "withdrawn_records": 1,
            "inactive_records": 1,
            "pending_suggestions": 507,
        },
        "checks": {},
        "reflow": [],
        "screenshots": [],
        "javascript_errors": [],
    }
    fixture = LibraryFixture()
    fixture.setUp()
    server = browser = page = None
    stage = "fixture"
    try:
        store, db = fixture.store, fixture.db
        long_thread = "thread-" + "a" * 180
        long_repository = "fixture/" + "repository-" * 12
        quote = "Cedar evidence <img src=x onerror=alert(1)>"
        for ident in range(1, 126):
            fixture.record(
                ident,
                content=quote
                if ident == 1
                else "Maple evidence"
                if ident == 112
                else "Cedar evidence",
                platform="instagram" if ident % 5 == 0 else "github",
                author="Other" if ident % 7 == 0 else "Fixture",
                thread_id=long_thread if ident == 1 else "thread-one",
                metadata={"repository": long_repository} if ident == 1 else {},
            )
        fixture.proposals(507)
        with db.connect() as connection:
            connection.execute(
                "UPDATE import_records SET metadata=? WHERE id=?",
                ('{"withdrawn":true}', f"{124:064x}"),
            )
            connection.execute(
                "UPDATE import_records SET metadata=? WHERE id=?",
                ('{"active_branch":false}', f"{125:064x}"),
            )
            connection.execute(
                "UPDATE import_records SET content=? WHERE id=?", (quote, f"{1000000:064x}")
            )
            connection.execute("UPDATE memory_proposals SET quote=?", (quote,))
            project_id = "a" * 32
            now = "2026-10-01T12:00:00+00:00"
            connection.execute(
                "INSERT INTO projects VALUES (?,?,?,'active',1,?,?)",
                (project_id, "Fixture project " + "long-name-" * 18, "Synthetic", now, now),
            )
            connection.execute(
                "INSERT INTO project_records VALUES (?,?,?)", (project_id, f"{1:064x}", now)
            )
        db.upsert_memory("preferences.editor", "Vim", "synthetic")
        app = WebApp(fixture.agent, "synthetic-library-review-token-" * 2)
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.set_default_timeout(10000)
            page.on("pageerror", lambda error: report["javascript_errors"].append(str(error)))
            page.goto(server.origin + "/#token=" + app.token)
            expect(page.locator("#shell")).to_be_visible()

            def navigate(view):
                button = page.locator(f'#workspace-nav [data-view="{view}"]')
                if not button.is_visible():
                    page.locator("#menu").click()
                button.click()

            def records():
                return page.locator("#import-records .record-link").all_text_contents()

            def proposals():
                return page.locator("#import-proposals [data-proposal-id]").evaluate_all(
                    "cards=>cards.map(card=>card.dataset.proposalId)"
                )

            def search_records(query):
                page.locator("#record-query").fill(query)
                page.locator("#record-search-form").evaluate("form=>form.requestSubmit()")

            stage = "bounded_record_paging_and_eligibility"
            navigate("library")
            expect(page.locator("#import-records .record-link")).to_have_count(50)
            first = records()
            page.locator("#record-next").click()
            expect(page.locator("#record-count")).to_contain_text("51–100")
            second = records()
            page.locator("#record-prev").click()
            expect(page.locator("#record-count")).to_contain_text("1–50")
            assert records() == first
            page.locator("#record-next").click()
            expect(page.locator("#record-count")).to_contain_text("51–100")
            assert records() == second
            page.locator("#record-next").click()
            expect(page.locator("#record-count")).to_contain_text("101–124")
            expect(page.locator("#record-next")).to_be_disabled()
            all_records = first + second + records()
            assert len(all_records) == len(set(all_records)) == 124, (
                len(all_records),
                len(set(all_records)),
                len(first),
                len(second),
                len(records()),
            )
            assert (
                "Fixture record 124" not in all_records and "Fixture record 125" not in all_records
            )
            report["paging"] = {"record_pages": 3, "unique_current_records": len(set(all_records))}
            report["checks"][stage] = True

            stage = "combined_filters_and_changed_scope_reset_cursor"
            page.locator("#library-narrow > summary").click()
            page.locator(".record-filters summary").click()
            page.locator("#record-category").select_option("github/document")
            page.locator("#record-author").fill("Fixture")
            page.locator("#record-from_date").fill("2026-09-01")
            page.locator("#record-to_date").fill("2026-09-30")
            page.locator("#record-thread_id").fill(long_thread)
            page.locator("#record-repository").fill(long_repository)
            page.locator("#record-project_id").select_option(project_id)
            search_records("Cedar")
            expect(page.locator("#import-records .record-link")).to_have_count(1)
            expect(page.locator("#record-count")).to_contain_text("1–1")
            expect(page.locator("#record-active-filters")).to_contain_text("Fixture project")
            assert not page.locator("#import-records img").count()
            page.locator("#import-records .record-link").click()
            expect(page.locator("#record-text")).to_contain_text(quote)
            assert not page.locator("#record-dialog img").count()
            page.locator("#record-close").click()
            expect(page.locator("#record-count")).to_contain_text("1–1")
            report["checks"][stage] = True
            report["checks"]["literal_evidence_never_becomes_html"] = True
            page.screenshot(path=str(output / "v095-library-desktop.png"))
            report["screenshots"].append("v095-library-desktop.png")

            # Reset all record controls before exercising request races.
            page.locator("#record-category").select_option("")
            for key in ("author", "from_date", "to_date", "thread_id", "repository"):
                page.locator("#record-" + key).fill("")
            page.locator("#record-project_id").select_option("")
            held = []
            pattern = re.compile(r"/api/import-record-page\?q=Cedar(?:&.*)?$")

            def hold(route):
                held.append(route)
                page.evaluate("window.libraryRequestHeld=true")

            stage = "record_stale_success_and_failure_are_ignored"
            page.route(pattern, hold)
            cedar = store.records_page(query="Cedar")
            for failure in (False, True):
                page.evaluate("window.libraryRequestHeld=false")
                search_records("Cedar")
                page.wait_for_function("()=>window.libraryRequestHeld")
                search_records("Maple")
                expect(page.locator("#import-records .record-link")).to_have_text(
                    "Fixture record 112"
                )
                route = held.pop()
                route.fulfill(
                    status=400 if failure else 200,
                    content_type="application/json",
                    body=json.dumps({"error": "stale record failure"} if failure else cedar),
                )
                page.wait_for_timeout(100)
                expect(page.locator("#import-records .record-link")).to_have_text(
                    "Fixture record 112"
                )
                expect(page.locator("#workspace-notice")).not_to_contain_text(
                    "stale record failure"
                )
            page.unroute(pattern, hold)
            report["checks"][stage] = True

            stage = "search_and_memory_subnavigation_keyboard"
            page.locator("#open-knowledge").focus()
            page.keyboard.press("ArrowRight")
            expect(page.locator("#library-tab-imports")).to_be_focused()
            expect(page.locator("#library-tab-imports")).to_have_attribute("aria-selected", "true")
            page.keyboard.press("End")
            expect(page.locator("#library-tab-notes")).to_be_focused()
            page.keyboard.press("Home")
            expect(page.locator("#open-knowledge")).to_be_focused()
            navigate("memory")
            page.locator("#memory-tab-approved").focus()
            page.keyboard.press("ArrowRight")
            expect(page.locator("#memory-tab-review")).to_be_focused()
            expect(page.locator("#memory-tab-review")).to_have_attribute("aria-selected", "true")
            report["checks"][stage] = True

            stage = "all_507_suggestions_are_paged_once"
            expect(page.locator("#import-proposals [data-proposal-id]")).to_have_count(50)
            found = proposals()
            while page.locator("#proposal-next").is_enabled():
                prior = proposals()
                page.locator("#proposal-next").click()
                page.wait_for_function(
                    "prior=>document.querySelector('[data-proposal-id]')?.dataset.proposalId!==prior",
                    arg=prior[0],
                )
                found += proposals()
            assert len(found) == len(set(found)) == 507
            assert found == [f"{ident:064x}" for ident in range(1, 508)]
            report["paging"].update(suggestion_pages=11, unique_suggestions=len(set(found)))
            last = proposals()
            page.locator("#proposal-prev").click()
            expect(page.locator("#import-proposals [data-proposal-id]")).to_have_count(50)
            page.locator("#proposal-next").click()
            expect(page.locator("#import-proposals [data-proposal-id]")).to_have_count(7)
            assert proposals() == last
            assert not page.locator("#import-proposals img").count()
            report["checks"][stage] = True

            stage = "review_draft_survives_navigation_and_remote_change_beyond_legacy_cap"
            ident = f"{507:064x}"
            card = page.locator(f'[data-proposal-id="{ident}"]')
            card.get_by_role("button", name="Edit suggestion", exact=True).click()
            draft = "My unsaved wording <img src=x>"
            card.get_by_role("textbox", name="Suggested wording").fill(draft)
            card.get_by_role("textbox", name="Memory key").fill("preferences.page507")
            expect(page.locator("#proposal-query")).to_be_disabled()
            expect(page.locator("#proposal-prev")).to_be_disabled()
            expect(page.locator("#proposal-next")).to_be_disabled()
            navigate("library")
            navigate("memory")
            page.evaluate("()=>refreshProposals(true)")
            expect(card.get_by_role("textbox", name="Suggested wording")).to_have_value(draft)
            # A separate browser tab changes this suggestion through the authenticated API.
            other = browser.new_page()
            other.goto(server.origin + "/#token=" + app.token)
            expect(other.locator("#shell")).to_be_visible()
            current = store.proposal(ident)
            result = other.evaluate(
                """async data=>{const response=await fetch('/api/import-proposal-edit',{
                  method:'POST',headers:{Authorization:'Bearer '+state.token,'Content-Type':'application/json'},
                  body:JSON.stringify(data)});return {status:response.status,body:await response.json()};}""",
                {
                    "id": ident,
                    "key": current["key"],
                    "value": "Changed in another tab",
                    "review_token": current["review_token"],
                },
            )
            assert result["status"] == 200
            other.close()
            card.get_by_role("button", name="Save suggestion", exact=True).click()
            expect(card.locator(".proposal-edit-result")).to_contain_text("changed")
            expect(card.get_by_role("textbox", name="Suggested wording")).to_have_value(draft)
            with page.expect_response(
                lambda response: response.url.endswith("/api/import-proposal/" + ident)
            ):
                card.get_by_role("button", name="Compare latest suggestion", exact=True).click()
            expect(card.locator(".proposal-comparison")).to_contain_text("Changed in another tab")
            card.get_by_role("button", name="Keep my wording", exact=True).click()
            card.get_by_role("button", name="Save suggestion", exact=True).click()
            expect(card.locator(".proposal-editor")).to_have_count(0)
            latest = store.proposal(ident)
            assert latest["status"] == "pending" and latest["value"] == draft
            assert latest["quote"] == quote and latest["original_value"] == "Value 507"
            assert [fact["key"] for fact in db.list_memories()] == ["preferences.editor"]
            report["checks"][stage] = True

            stage = "proposal_key_filter_resets_page_and_ignores_stale_results"
            page.locator("#proposal-query").fill("page507")
            expect(page.locator("#import-proposals [data-proposal-id]")).to_have_count(1)
            expect(page.locator("#proposal-prev")).to_be_disabled()
            expect(card).to_contain_text(draft)
            proposal_pattern = re.compile(
                r"/api/import-proposal-page\?status=pending&q=fixture(?:&.*)?$"
            )
            page.route(proposal_pattern, hold)
            fixture_page = store.proposals_page(query="fixture")
            for failure in (False, True):
                page.evaluate("window.libraryRequestHeld=false")
                page.locator("#proposal-query").fill("fixture")
                page.wait_for_function("()=>window.libraryRequestHeld")
                page.locator("#proposal-query").fill("page507")
                expect(page.locator("#import-proposals [data-proposal-id]")).to_have_count(1)
                held.pop().fulfill(
                    status=400 if failure else 200,
                    content_type="application/json",
                    body=json.dumps(
                        {"error": "stale proposal failure"} if failure else fixture_page
                    ),
                )
                page.wait_for_timeout(100)
                expect(page.locator("#import-proposals [data-proposal-id]")).to_have_count(1)
                expect(card).to_contain_text(draft)
                expect(page.locator("#workspace-notice")).not_to_contain_text(
                    "stale proposal failure"
                )
            page.unroute(proposal_pattern, hold)
            report["checks"][stage] = True
            page.screenshot(path=str(output / "v095-memory-review-desktop.png"))
            report["screenshots"].append("v095-memory-review-desktop.png")

            stage = "approved_correction_draft_survives_navigation_and_refresh"
            page.locator("#memory-tab-approved").click()
            correction = page.get_by_role("textbox", name="Correct preferences.editor", exact=True)
            correction.fill("Unsaved correction")
            navigate("library")
            page.evaluate("()=>refreshContinuity(true)")
            navigate("memory")
            page.evaluate("()=>memories()")
            expect(correction).to_have_value("Unsaved correction")
            page.get_by_role("button", name="Cancel correction", exact=True).click()
            expect(correction).to_have_value("Vim")
            report["checks"][stage] = True

            stage = "subview_mobile_reflow"
            for width in (390, 736, 1024, 1440):
                page.set_viewport_size({"width": width, "height": 1000})
                for view, subsection in (("library", "search"), ("memory", "review")):
                    page.evaluate(
                        "([view,section])=>selectWorkspaceSection(view,section)", [view, subsection]
                    )
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), (
                        width,
                        view,
                    )
                    report["reflow"].append({"width": width, "view": view, "no_overflow": True})
                    if width == 390:
                        filename = "v095-" + view + "-mobile.png"
                        page.screenshot(path=str(output / filename))
                        report["screenshots"].append(filename)
            report["checks"][stage] = True
            assert not report["javascript_errors"], report["javascript_errors"]
            report["checks"]["no_javascript_errors"] = True
            browser.close()
            browser = None
    except Exception:
        report["failed_stage"] = stage
        report["failure"] = traceback.format_exc()
        raise
    finally:
        if server:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
        fixture.tearDown()
        (output / "library-paging-ui-verification.json").write_text(
            json.dumps(report, indent=2) + "\n"
        )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
