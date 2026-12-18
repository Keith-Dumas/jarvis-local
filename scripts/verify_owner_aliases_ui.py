"""Exercise owner-name review in Chromium using disposable synthetic imports."""

import json
import sys
import threading
from dataclasses import replace
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_owner_aliases import OwnerAliasTests

from jarvis.web import LocalServer, WebApp


def main():
    output = Path(__file__).resolve().parents[1] / "dist"
    output.mkdir(exist_ok=True)
    report = {"synthetic_data_only": True, "checks": {}, "javascript_errors": []}
    fixture = OwnerAliasTests()
    fixture.setUp()
    fixture.agent.settings = replace(fixture.settings, import_watch=False)
    rows = fixture.messages(["Robin", "Other"], content="A neutral fixture message.")
    before = fixture.evidence()
    app = WebApp(fixture.agent, "synthetic-owner-alias-token-" * 2)
    server = LocalServer(("127.0.0.1", 0), app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    browser = None
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda error: report["javascript_errors"].append(str(error)))
            held_profile = []

            def hold_initial_profile(route):
                held_profile.append(route)
                page.evaluate("window.ownerAliasStateHeld=true")

            profile_path = "**/api/continuity/state"
            page.route(profile_path, hold_initial_profile)
            page.goto(server.origin + "/#token=" + app.token)
            expect(page.locator("#shell")).to_be_visible()

            def navigate(view):
                button = page.locator(f'#workspace-nav [data-view="{view}"]')
                if not button.is_visible():
                    page.locator("#menu").click()
                button.click()

            navigate("memory")
            page.locator("#memory-tab-accounts").click()
            field = page.locator("#owner-aliases")
            page.wait_for_function("()=>window.ownerAliasStateHeld===true")
            expect(field).to_be_disabled()
            expect(page.get_by_role("button", name="Save my names", exact=True)).to_be_disabled()
            expect(
                page.get_by_role("button", name="Cancel name edits", exact=True)
            ).to_be_disabled()
            expect(page.locator("#owner-aliases-form")).to_contain_text(
                "Loading your saved names before editing"
            )
            for held in held_profile:
                held.continue_()
            page.unroute(profile_path, hold_initial_profile)
            expect(field).to_be_enabled()
            expect(page.get_by_role("button", name="Save my names", exact=True)).to_be_enabled()
            report["checks"]["initial_snapshot_load_disables_edit_save_and_cancel"] = True
            expect(field).to_have_value("")
            field.fill("Robin\nAvery")
            page.get_by_role("button", name="Save my names", exact=True).click()
            expect(page.locator("#continuity-notice")).to_contain_text("Your names are saved")
            assert fixture.identity.snapshot()["aliases"] == ["Robin", "Avery"]
            assert fixture.self_names(rows) == {"Robin": True, "Other": False}
            assert fixture.evidence() == before
            assert fixture.db.list_memories() == []
            assert fixture.imports.store.proposals() == []
            report["checks"]["save_identifies_messages_without_rewriting_or_approving"] = True

            field.fill("Robin\nUnsaved fixture name")
            page.locator("#memory-tab-history").click()
            expect(page.locator("#memory-history")).to_contain_text("Updated names: Robin, Avery")
            page.locator("#memory-tab-accounts").click()
            page.evaluate("refreshContinuity(true)")
            expect(field).to_have_value("Robin\nUnsaved fixture name")
            assert fixture.identity.snapshot()["aliases"] == ["Robin", "Avery"]
            page.get_by_role("button", name="Cancel name edits", exact=True).click()
            expect(field).to_have_value("Robin\nAvery")
            report["checks"]["draft_survives_navigation_refresh_and_cancel"] = True

            field.fill("Robin\nLocal correction")
            fixture.identity.replace_aliases(
                ["Remote fixture name"], fixture.identity.snapshot()["review_token"]
            )
            page.evaluate("refreshContinuity(true)")
            expect(field).to_have_value("Robin\nLocal correction")
            page.get_by_role("button", name="Save my names", exact=True).click()
            expect(page.locator("#continuity-notice")).to_contain_text("changed")
            assert fixture.identity.snapshot()["aliases"] == ["Remote fixture name"]
            expect(field).to_have_value("Robin\nLocal correction")
            expect(field).to_be_enabled()
            expect(page.get_by_role("button", name="Save my names", exact=True)).to_be_enabled()
            page.get_by_role("button", name="Cancel name edits", exact=True).click()
            expect(field).to_have_value("Remote fixture name")
            report["checks"]["stale_save_rejected_without_overwriting_remote_or_draft"] = True

            literal = "<img src=x onerror=alert(1)>"
            field.fill("Robin\n" + literal)
            page.get_by_role("button", name="Save my names", exact=True).click()
            expect(page.locator("#continuity-notice")).to_contain_text("Your names are saved")
            expect(field).to_have_value("Robin\n" + literal)
            page.locator("#memory-tab-history").click()
            expect(page.locator("#memory-history")).to_contain_text(literal)
            assert page.locator("#memory-history img").count() == 0
            page.locator("#memory-tab-accounts").click()
            report["checks"]["literal_names_and_history_render_as_text"] = True

            account = page.locator("#import-authors .card").filter(
                has=page.locator("p", has_text="instagram: Robin (")
            )
            account.get_by_role("button", name="This isn’t me", exact=True).click()
            expect(account.get_by_role("button", name="This is me", exact=True)).to_be_visible()
            expect(page.locator("#owner-aliases-form")).to_contain_text(
                "Excluded accounts: instagram · robin"
            )
            assert fixture.self_names(rows) == {"Robin": False, "Other": False}
            assert fixture.identity.snapshot()["aliases"] == ["Robin", literal]
            assert fixture.db.list_memories() == []
            account.get_by_role("button", name="This is me", exact=True).click()
            expect(account.get_by_role("button", name="This isn’t me", exact=True)).to_be_visible()
            expect(page.locator("#owner-aliases-form")).to_contain_text("No account exclusions")
            assert fixture.self_names(rows) == {"Robin": True, "Other": False}
            assert fixture.identity.snapshot()["excluded_accounts"] == []
            assert fixture.db.list_memories() == []
            assert fixture.imports.store.proposals() == []
            report["checks"]["account_exclusion_overrides_alias_and_explicit_relink_restores"] = (
                True
            )

            for width in (1440, 768, 390):
                page.set_viewport_size({"width": width, "height": 950})
                assert field.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
                assert page.locator("#workspace-view").evaluate(
                    "el=>el.scrollWidth<=el.clientWidth+1"
                )
            report["checks"]["desktop_tablet_mobile_reflow"] = True
            assert not report["javascript_errors"]
            report["checks"]["no_javascript_errors"] = True
            browser.close()
            browser = None
    finally:
        if browser:
            browser.close()
        server.shutdown()
        server.server_close()
        thread.join(2)
        fixture.tearDown()
        (output / "owner-aliases-ui-verification.json").write_text(
            json.dumps(report, indent=2) + "\n"
        )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
