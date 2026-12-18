"""Verify imported conversation attribution in Chromium using temporary exports only."""

import json
import re
import sys
import threading
import traceback
from dataclasses import replace
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_library_paging import LibraryFixture

from jarvis.import_service import ImportService
from jarvis.web import LocalServer, WebApp


def main():
    output = Path(__file__).resolve().parents[1] / "dist"
    output.mkdir(exist_ok=True)
    report = {
        "synthetic_data_only": True,
        "real_library_access": False,
        "fake_model": True,
        "checks": {},
        "reflow": [],
        "javascript_errors": [],
    }
    fixture = LibraryFixture()
    fixture.setUp()
    server = browser = None
    stage = "fixture"
    try:
        # Every path, original and database belongs to the disposable fixture.
        fixture.settings = replace(fixture.settings, import_watch=False)
        fixture.agent.settings = fixture.settings
        imports = ImportService(fixture.settings, fixture.db)
        hostile_sender = '<img src=x onerror="window.senderExecuted=true">'
        first_thread, second_thread = "synthetic-workshop-one", "synthetic-workshop-two"

        def meta_export(filename, title, thread_id, senders):
            path = fixture.root / filename
            path.write_text(
                json.dumps(
                    {
                        "title": title,
                        "thread_path": thread_id,
                        "participants": [{"name": name} for name in senders]
                        + [{"name": "Declared but silent"}],
                        "messages": [
                            {
                                "sender_name": name,
                                "timestamp_ms": 1700000000000 + index * 1000,
                                "content": f"AttributionToken {title} message {index}.",
                            }
                            for index, name in enumerate(senders)
                        ],
                    }
                )
            )
            result = imports.import_path(path)
            assert result["status"] == "complete", result
            return result

        meta_export(
            "instagram-first.json",
            "Workshop conversation",
            first_thread,
            ["Robin", "summercloud", "Avery", hostile_sender],
        )
        meta_export(
            "instagram-second.json", "Separate conversation", second_thread, ["Robin", "Other"]
        )
        meta_export(
            "meta-cross-platform.json", "Other platform", first_thread, ["Platform-only sender"]
        )
        meta_export(
            "instagram-bounded.json",
            "Bounded conversation",
            "synthetic-bounded",
            ["Repeated sender"] * 1002,
        )
        document_path = fixture.root / "plain-note.txt"
        document_path.write_text("AttributionToken plain document evidence.")
        assert imports.import_path(document_path)["status"] == "complete"

        with fixture.db.connect() as connection:
            rows = [dict(row) for row in connection.execute("SELECT * FROM import_records")]
        first = next(
            row for row in rows if row["thread_id"] == first_thread and row["author"] == "Robin"
        )
        other = next(row for row in rows if row["thread_id"] == second_thread)
        bounded = next(row for row in rows if row["thread_id"] == "synthetic-bounded")
        plain = next(row for row in rows if row["kind"] != "message")
        cross_platform = next(row for row in rows if row["author"] == "Platform-only sender")
        report["fixture_counts"] = {
            "records": len(rows),
            "message_records": sum(row["kind"] == "message" for row in rows),
            "large_thread_messages": 1002,
        }

        app = WebApp(fixture.agent, "synthetic-attribution-token-" * 2)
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

            def navigate(view, subsection):
                button = page.locator(f'#workspace-nav [data-view="{view}"]')
                if not button.is_visible():
                    page.locator("#menu").click()
                button.click()
                page.locator(
                    "#open-knowledge"
                    if view == "library" and subsection == "search"
                    else f"#{view}-tab-{subsection}"
                ).click()

            def scoped_search(thread_id, platform="instagram"):
                page.locator("#knowledge-query").fill("AttributionToken")
                if not page.locator("#knowledge-platform").is_visible():
                    page.locator("#library-options > summary").click()
                page.locator("#knowledge-platform").fill(platform)
                page.locator("#knowledge-thread_id").fill(thread_id)
                page.locator("#continuity-search").evaluate("form=>form.requestSubmit()")

            def open_record(record):
                page.evaluate("id=>openRecord(id)", record["id"])
                expect(page.locator("#record-dialog")).to_be_visible()
                expect(page.locator("#record-text")).to_contain_text(record["content"])

            def close_record():
                page.locator("#record-close").click()
                # Native dialog close is a queued event. Let its invalidation
                # settle before starting another programmatic source lookup.
                page.wait_for_function("()=>selectedRecord===null")

            stage = "record_deep_link_requires_normal_authentication"
            linked_page = browser.new_page()
            linked_reads = []
            linked_page.on("pageerror", lambda error: report["javascript_errors"].append(str(error)))
            linked_page.on(
                "request",
                lambda request: linked_reads.append(request.url)
                if "/api/import-record/" in request.url else None,
            )
            linked_page.goto(server.origin + "/#record=" + first["id"])
            expect(linked_page.locator("#login")).to_be_visible()
            expect(linked_page.locator("#record-dialog")).to_be_hidden()
            assert linked_reads == []
            assert "#" not in linked_page.url
            linked_page.locator("#access-key").fill(app.token)
            linked_page.locator("#login-form button").click()
            expect(linked_page.locator("#record-dialog")).to_be_visible()
            expect(linked_page.locator("#record-text")).to_have_text(first["content"])
            assert linked_reads == [server.origin + "/api/import-record/" + first["id"]]
            linked_page.locator("#record-close").click()
            linked_page.wait_for_function("()=>selectedRecord===null")
            linked_page.evaluate("location.hash='record=../../invalid'")
            linked_page.wait_for_function("()=>!location.hash")
            expect(linked_page.locator("#record-dialog")).to_be_hidden()
            assert len(linked_reads) == 1
            linked_page.evaluate("id=>{location.hash='record='+id;}", plain["id"])
            expect(linked_page.locator("#record-dialog")).to_be_visible()
            expect(linked_page.locator("#record-text")).to_have_text(plain["content"])
            linked_page.close()
            report["checks"][stage] = True

            stage = "accounts_preserve_distinct_names_and_confirm_only_selected_sender"
            navigate("memory", "accounts")
            authors = page.locator("#import-authors .card")
            robin = authors.filter(has=page.get_by_text("instagram: Robin (2 records)", exact=True))
            expect(robin).to_have_count(1)
            robin.get_by_role("button", name="This is me", exact=True).click()
            expect(robin).to_contain_text("Confirmed as your account")
            for name in ("summercloud", "Avery"):
                card = authors.filter(
                    has=page.get_by_text(f"instagram: {name} (1 records)", exact=True)
                )
                expect(card.get_by_role("button", name="This is me", exact=True)).to_be_visible()
                expect(card).not_to_contain_text("Confirmed as your account")
            identities = imports.store.authors()
            assert {(row["platform"], row["author"]) for row in identities if row["is_self"]} == {
                ("instagram", "Robin")
            }
            assert not fixture.db.list_memories()
            report["checks"][stage] = True

            stage = "scoped_search_and_original_show_observed_sender_identity"
            navigate("library", "search")
            scoped_search(first_thread)
            expect(page.locator("#knowledge-results > article")).to_have_count(4)
            expect(
                page.locator("#knowledge-results .conversation-attribution").first
            ).to_be_visible()
            attribution_text = page.locator("#knowledge-results").inner_text()
            for name in ("Robin", "summercloud", "Avery"):
                assert name in attribution_text, name
            robin_excerpt = next(
                card
                for card in page.locator("#knowledge-results > article").all()
                if first["content"] in card.locator(":scope > pre").inner_text()
            )
            robin_excerpt.get_by_role("button", name="Open original record", exact=True).click()
            expect(page.locator("#record-conversation")).to_contain_text(first_thread)
            roster = page.locator("#record-senders")
            for name in ("Robin", "summercloud", "Avery", hostile_sender):
                expect(roster).to_contain_text(name)
            expect(roster).not_to_contain_text("Declared but silent")
            expect(roster).not_to_contain_text("Other")
            expect(roster).not_to_contain_text("Platform-only sender")
            assert not page.locator("#record-dialog img, #knowledge-results img").count()
            assert page.evaluate("window.senderExecuted!==true")
            detail = imports.store.record(first["id"])
            assert detail["author_is_self"] is True
            observed = detail["conversation"]["observed_senders"]
            assert {row["author"] for row in observed if row["is_self"]} == {"Robin"}
            assert {row["author"] for row in observed} == {
                "Robin",
                "summercloud",
                "Avery",
                hostile_sender,
            }
            expect(page.locator("#record-attribution")).to_contain_text(
                re.compile("you|your", re.I)
            )
            report["checks"][stage] = True
            report["checks"]["untrusted_sender_names_render_as_text"] = True
            close_record()

            stage = "another_thread_and_platform_never_inherit_previous_roster"
            for record, expected, excluded in (
                (other, ["Robin", "Other"], ["summercloud", "Avery", hostile_sender]),
                (cross_platform, ["Platform-only sender"], ["Robin", "Avery", "Other"]),
            ):
                open_record(record)
                expect(page.locator("#record-conversation")).to_contain_text(record["thread_id"])
                for name in expected:
                    expect(roster).to_contain_text(name)
                for name in excluded:
                    expect(roster).not_to_contain_text(name)
                close_record()
            report["checks"][stage] = True

            stage = "plain_document_clears_and_hides_conversation_context"
            open_record(first)
            close_record()
            open_record(plain)
            expect(page.locator("#record-conversation")).to_be_hidden()
            expect(page.locator("#record-senders")).to_be_hidden()
            assert page.locator("#record-conversation").text_content() == ""
            assert page.locator("#record-senders").text_content() == ""
            close_record()
            report["checks"][stage] = True

            stage = "large_thread_explicitly_labels_bounded_observed_sender_sample"
            open_record(bounded)
            expect(page.locator("#record-senders")).to_contain_text("Repeated sender")
            bounded_detail = imports.store.record(bounded["id"])["conversation"]
            assert bounded_detail["sample_limit"] == 1000
            assert bounded_detail["sample_truncated"] is True
            assert bounded_detail["has_more"] is True
            expect(page.locator("#record-conversation")).to_contain_text(
                re.compile("sample|partial|1,?000|bounded", re.I)
            )
            close_record()
            report["checks"][stage] = True

            stage = "stale_record_success_does_not_replace_current_document"
            held = []
            pattern = re.compile(r"/api/import-record/" + first["id"] + r"$")

            def hold(route):
                held.append(route)
                page.evaluate("window.attributionRequestHeld=true")

            page.route(pattern, hold)
            page.evaluate("window.attributionRequestHeld=false")
            page.evaluate("id=>{openRecord(id).catch(()=>{});}", first["id"])
            page.wait_for_function("()=>window.attributionRequestHeld")
            open_record(plain)
            held.pop().fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(imports.store.record(first["id"])),
            )
            page.wait_for_timeout(100)
            expect(page.locator("#record-text")).to_have_text(plain["content"])
            expect(page.locator("#record-conversation")).to_be_hidden()
            expect(page.locator("#record-senders")).to_be_hidden()
            page.unroute(pattern, hold)
            close_record()
            report["checks"][stage] = True

            stage = "desktop_and_mobile_attribution_reflow"
            open_record(first)
            for width in (390, 736, 1024, 1440):
                page.set_viewport_size({"width": width, "height": 1000})
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), width
                assert page.locator("#record-dialog").evaluate(
                    "dialog=>dialog.scrollWidth<=dialog.clientWidth+1"
                ), width
                report["reflow"].append({"width": width, "no_overflow": True})
            close_record()
            assert not report["javascript_errors"], report["javascript_errors"]
            report["checks"][stage] = True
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
        (output / "conversation-attribution-ui-verification.json").write_text(
            json.dumps(report, indent=2) + "\n"
        )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
