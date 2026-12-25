"""Personal chat search with a synthetic inbox, real local index and no inference."""

import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

from jarvis import inbox_lookup
from jarvis.identity import OwnerIdentityService
from jarvis.import_service import ImportService

ENDPOINT = "**/api/continuity/inbox-lookup"
LIBRARY_SEARCH = "**/api/continuity/search"


def seed(f):
    users = ["Cedar", "Pine"]
    f.settings.inbox.mkdir(exist_ok=True)
    export = f.settings.inbox / "instagram-fixture.json"
    export.write_text(
        json.dumps(
            {
                "title": "<b>Test</b>",
                "thread_path": "test",
                "participants": [{"name": name} for name in users],
                "messages": [
                    {
                        "sender_name": user,
                        "timestamp_ms": 1700000000000 + i * 1000,
                        "content": "Maple "
                        + ("spring <img src=x onerror=alert(1)>" if i == 0 else "autumn"),
                    }
                    for i, user in enumerate(users)
                ]
                + [
                    {
                        "sender_name": "Cedar",
                        "timestamp_ms": 1710000000000 + i * 1000,
                        "content": f"Timberline season {i}",
                    }
                    for i in range(11)
                ],
            }
        )
    )
    assert ImportService(f.settings, f.db).import_path(export)["status"] == "complete"
    owners = OwnerIdentityService(f.db)
    owners.replace_aliases(["Cedar"], owners.snapshot()["review_token"])


def check(page, f):
    errors, requests = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda req: requests.append(req.url))
    page.route("**/api/agents", lambda r: r.fulfill(json={"agents": [], "job": None}))
    page.set_default_timeout(5500)
    page.goto(f.server.origin + "/#token=" + f.app.token)
    open_workspace(page, "chat")
    prompt = page.locator("#prompt")
    inbox = page.locator("#chat-inbox")
    query = page.locator("#chat-inbox-query")
    source = page.locator("#chat-inbox-platform")
    owner = page.locator("#chat-inbox-owner")
    dialog = page.locator("#chat-inbox-dialog")
    search = page.locator("#chat-inbox-search")
    hits = dialog.locator("article")
    status = page.locator("#chat-inbox-status")
    zone = page.locator("#chat-inbox-zone")
    boxes = hits.get_by_role("checkbox")
    group = page.locator("#chat-inbox-all")
    reset = page.locator("#chat-inbox-clear")
    close = page.locator("#chat-inbox-close")
    question = "Which season did I mention?"
    prompt.fill(question)
    inbox.click()
    expect(query).to_be_focused()
    assert not any(x.endswith("/inbox-lookup") for x in requests)
    query.fill("a" * 181)
    search.click()
    expect(status).to_contain_text("180")
    query.evaluate("""field=>{
      const clipboardData=new DataTransfer();
      clipboardData.setData('text/plain','Maple\\nautumn');
      field.dispatchEvent(new ClipboardEvent('paste',{clipboardData,cancelable:true}));
    }""")
    expect(status).to_contain_text("single line")
    assert not any(x.endswith("/inbox-lookup") for x in requests)
    query.fill("Maple")
    source.select_option("github")
    search.click()
    expect(status).to_contain_text("No matches")
    source.select_option("instagram")
    with page.expect_response(ENDPOINT) as response:
        query.press("Enter")
    assert response.value.request.post_data_json == dict(
        query="Maple", platform="instagram", owner_only=False
    )
    expect(hits).to_have_count(2)
    expect(dialog).to_contain_text("You · Cedar")
    expect(dialog).to_contain_text("Other or unconfirmed sender · Pine")
    expect(dialog).to_contain_text("Maple spring")
    expect(dialog).to_contain_text("Instagram · ")
    expect(hits.first.locator("time")).to_contain_text("GMT-06:00")
    zone.select_option("utc")
    assert sorted(hits.locator("time").all_text_contents()) == [
        "2023-11-14 22:13:20 UTC",
        "2023-11-14 22:13:21 UTC",
    ]
    boxes.first.check()
    expect(group).to_have_text("Ask about 1 selected")
    expect(dialog.locator("b,img,script,iframe")).to_have_count(0)
    assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+2")
    owner.check()
    expect(hits).to_have_count(0)
    expect(reset).to_be_hidden()
    with page.expect_response(ENDPOINT) as response:
        search.click()
    assert response.value.request.post_data_json == dict(
        query="Maple", platform="instagram", owner_only=True
    )
    [item] = response.value.json()
    expect(hits).to_have_count(1)
    expect(hits).not_to_contain_text("Pine")
    hits.get_by_role("button", name="Ask about this").click()
    expect(prompt).to_have_value(
        "/inbox instagram mine " + item["source_id"] + ": Maple\n" + question
    )
    expect(prompt).to_be_focused()
    expect(dialog).not_to_be_visible()
    expect(page.locator("#send")).to_be_enabled()
    page.locator("#inbox-detach").click()
    expect(prompt).to_have_value(question)
    prompt.fill("")
    inbox.click()
    expect(owner).not_to_be_checked()
    expect(source).to_have_value("all")
    expect(hits).to_have_count(0)
    query.fill("Maple")
    with page.expect_response(ENDPOINT) as response:
        query.press("Enter")
    maple_ids = [hit["source_id"] for hit in response.value.json()]
    assert len(maple_ids) == 2
    group.click()
    maple_header = "/inbox all all " + ",".join(maple_ids) + ": Maple\n"
    expect(prompt).to_have_value(maple_header)
    expect(page.locator("#inbox-draft-status")).to_contain_text("2 selected excerpts")
    expect(page.locator("#send")).to_be_disabled()
    prompt.press("Enter")
    expect(prompt).to_be_focused()
    prompt.press_sequentially(question)
    expect(page.locator("#send")).to_be_enabled()
    assert not any(url.endswith(("/api/chat", "/api/model-load")) for url in requests)
    assert not f.provider.received and f.provider.embedding_calls == 0
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
    page.route(
        "**/api/chat",
        lambda route: route.fulfill(
            status=400, json={"error": "No current match. Open Inbox and search again."}
        ),
    )
    with page.expect_response("**/api/chat") as rejected:
        page.locator("#send").click()
    expected = maple_header + question
    assert rejected.value.request.post_data_json["prompt"] == expected
    expect(page.locator("#notice")).to_contain_text("search again")
    expect(prompt).to_have_value(expected)
    expect(page.locator("#chat-page")).to_be_disabled()
    expect(page.locator("#send")).to_be_enabled()
    page.evaluate("newConversation({id:'project',name:'Example'})")
    expect(inbox).to_be_hidden()
    expect(prompt).to_have_value(question)
    page.evaluate("newConversation()")
    expect(inbox).to_be_visible()

    # Real local index, different source IDs across page boundaries.
    inbox.click()
    query.fill("Maple marigoldxyz")
    query.press("Enter")
    expect(hits).to_have_count(2)
    expect(hits.first).to_contain_text("Matches some search terms")
    expect(status).to_contain_text("Partial search")
    query.fill("Timberline")
    with page.expect_response(ENDPOINT) as first:
        query.press("Enter")
    expect(hits).to_have_count(8)
    expect(hits.first).not_to_contain_text("Matches some search terms")
    expect(status).not_to_contain_text("Partial search")
    expect(group).to_have_text("Ask about first 8")
    boxes.first.check()
    zone.select_option("utc")
    with page.expect_response(ENDPOINT) as second:
        page.locator("#chat-inbox-more").click()
    assert second.value.request.post_data_json["page"] == 1
    expect(hits).to_have_count(11)
    expect(status).not_to_contain_text("Partial search")
    expect(boxes.first).to_be_checked()
    expect(hits.last.locator("time")).to_contain_text(" UTC")
    expect(page.locator("#chat-inbox-more")).to_be_hidden()
    pages = first.value.json() + second.value.json()
    assert len({row["source_id"] for row in pages}) == 11
    boxes.last.check()
    expect(group).to_have_text("Ask about 2 selected")
    expect(hits.last.get_by_role("button", name="Ask only this")).to_be_visible()
    assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+2")
    group.click()
    pair = [pages[0]["source_id"], pages[-1]["source_id"]]
    expected = "/inbox all all " + ",".join(pair) + ": Timberline\n" + question
    expect(prompt).to_have_value(expected)
    expect(page.locator("#inbox-draft-status")).to_contain_text("2 selected excerpts")
    # The real command parser must recheck both pins. Sending via the mocked
    # endpoint simulates a stale selection and must preserve the entire draft.
    body, selected = inbox_lookup.resolve(f.agent, expected, None)
    assert body == question
    assert [row["source_id"] for row in selected] == pair
    with page.expect_response("**/api/chat") as rejected:
        page.locator("#send").click()
    assert rejected.value.request.post_data_json["prompt"] == expected
    expect(prompt).to_have_value(expected)
    expect(page.locator("#send")).to_be_enabled()
    page.locator("#inbox-detach").click()
    expect(prompt).to_have_value(question)
    prompt.fill(expected)
    # Replacing an attached pair strips the old header but keeps the question.
    inbox.click()
    query.fill("Timberline")
    query.press("Enter")
    page.locator("#chat-inbox-more").click()
    expect(hits).to_have_count(11)
    hits.last.get_by_role("button", name="Ask about this").click()
    expect(prompt).to_have_value(
        "/inbox all all " + pages[-1]["source_id"] + ": Timberline\n" + question
    )
    page.locator("#inbox-detach").click()

    # Pin exactly the visible first eight even after paging. Removing one
    # between attach and send must fail instead of pulling in the ninth.
    inbox.click()
    query.fill("Timberline")
    with page.expect_response(ENDPOINT) as first:
        query.press("Enter")
    page.locator("#chat-inbox-more").click()
    expect(hits).to_have_count(11)
    group.click()
    pins = [hit["source_id"] for hit in first.value.json()]
    assert len(pins) == 8
    expected = "/inbox all all " + ",".join(pins) + ": Timberline\n" + question
    expect(prompt).to_have_value(expected)
    _, selected = inbox_lookup.resolve(f.agent, prompt.input_value(), None)
    assert [row["source_id"] for row in selected] == pins
    with f.db.connect() as db:
        db.execute(
            "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',1) WHERE id=?",
            (selected[0]["record_id"],),
        )
    with f.assertRaisesRegex(ValueError, "No current match"):
        inbox_lookup.resolve(f.agent, prompt.input_value(), None)
    page.locator("#inbox-detach").click()
    # Explicit legacy commands still request a fresh first page.
    legacy = "/inbox all all matches: Timberline\n" + question
    _, fresh = inbox_lookup.resolve(f.agent, legacy, None)
    assert len(fresh) == 8 and pins[0] not in {row["source_id"] for row in fresh}
    prompt.fill(legacy)
    expect(page.locator("#inbox-draft-status")).to_contain_text("First page rechecked")
    page.locator("#inbox-detach").click()

    # Simulate bounded, invalid and rejected responses without private data.
    waiting = []

    def mocked(route):
        data = route.request.post_data_json
        if data["query"] == "clocks":
            stamps = [
                "2026-03-02T05:30:00.123456+05:30",
                "2026-03-01T19:56:00-04:00",
                "2026-03-01T17:45:00",
                "2026-03-01",
                None,
                "bogus",
            ]
            route.fulfill(
                json=[
                    dict(item, source_id=f"K{i:016x}", occurred_at=stamp, author_is_self=(i == 0))
                    for i, stamp in enumerate(stamps)
                ]
            )
            return
        if data["query"] == "many":
            # Simulate a server continuing to advertise more at the page limit.
            start = 8 * data.get("page", 0)
            route.fulfill(
                json=[
                    dict(item, source_id=f"K{i:016x}", text=f"Long list {i}", has_more=True)
                    for i in range(start, start + 8)
                ]
            )
            return
        if data["query"] == "pages":
            if data.get("page"):
                waiting.append(route)
            else:
                route.fulfill(
                    json=[
                        dict(item, source_id=f"K{i:016x}", text=f"Page one {i}", has_more=True)
                        for i in range(8)
                    ]
                )
            return
        if data["query"] == "slow":
            waiting.append(route)
            return
        if data["query"] == "error":
            route.fulfill(status=400, json={"error": "Check the search phrase."})
            return
        row = {**item, "search_limited": True, "ranking_limited": True}
        if data["query"] == "unsafe":
            row["source_id"] = "K1234\nother text"
        route.fulfill(json=[row])

    page.route(ENDPOINT, mocked)
    inbox.click()
    query.fill("clocks")
    search.click()
    expect(hits).to_have_count(6)
    before = len(requests)
    boxes.first.check()
    zone.select_option("original")
    expect(hits.first).to_contain_text("2026-03-02 05:30:00.123456 UTC+05:30")
    expect(hits.nth(1)).to_contain_text("2026-03-01 19:56:00 UTC-04:00")
    expect(hits.first).to_contain_text("You · Cedar")
    expect(hits.nth(1)).to_contain_text("Other or unconfirmed sender · Cedar")
    zone.select_option("utc")
    expect(hits.first).to_contain_text("2026-03-02 00:00:00.123456 UTC")
    expect(hits.nth(1)).to_contain_text("2026-03-01 23:56:00 UTC")
    expect(hits.nth(2)).to_contain_text("2026-03-01 17:45:00 · time zone unknown")
    expect(hits.nth(3)).to_contain_text("2026-03-01 · time zone unknown")
    for index in (4, 5):
        expect(hits.nth(index)).to_contain_text("Date unknown")
    expect(boxes.first).to_be_checked()
    assert not any(url.endswith("/inbox-lookup") for url in requests[before:])
    query.fill("slow")
    with page.expect_request(ENDPOINT):
        search.click()
    query.fill("newer")
    with page.expect_response(ENDPOINT):
        waiting.pop().fulfill(json=[item])
    expect(hits).to_have_count(0)
    expect(status).to_have_text("")
    for term, expected in (
        ("error", "Check the search phrase."),
        ("unsafe", "Search again"),
        ("bounded", "Partial search"),
    ):
        query.fill(term)
        search.click()
        expect(status).to_contain_text(expected)
    expect(hits).to_have_count(1)
    query.fill("modified")
    expect(hits).to_have_count(0)
    more = page.locator("#chat-inbox-more")
    query.fill("pages")
    query.press("Enter")
    expect(hits).to_have_count(8)
    expect(group).to_have_text("Ask about first 8")
    with page.expect_request(ENDPOINT) as request:
        more.click()
    assert request.value.post_data_json == dict(
        query="pages", platform="all", owner_only=False, page=1
    )
    expect(more).to_be_disabled()
    # Changing scope while the second page is in flight must drop the whole result set.
    owner.check()
    with page.expect_response(ENDPOINT):
        waiting.pop().fulfill(json=[item])
    expect(hits).to_have_count(0)
    expect(group).to_be_hidden()
    expect(more).to_be_hidden()
    search.click()
    expect(hits).to_have_count(8)
    with page.expect_request(ENDPOINT):
        more.click()
    waiting.pop().fulfill(status=400, json={"error": "Temporary lookup error"})
    expect(status).to_have_text("Temporary lookup error")
    expect(more).to_be_enabled()
    expect(hits).to_have_count(8)
    with page.expect_request(ENDPOINT) as retry:
        more.click()
    assert retry.value.post_data_json["page"] == 1
    assert retry.value.post_data_json["owner_only"] is True
    with page.expect_response(ENDPOINT):
        waiting.pop().fulfill(
            json=[
                dict(item, source_id="K0000000000000007", text="Duplicate from shifted page"),
                dict(
                    item,
                    source_id="K0000000000000008",
                    occurred_at="2026-01-01T12:40:00",
                    partial_match=True,
                    text="Search fragment",
                    preview_offset=450,
                    has_more=False,
                ),
            ]
        )
    expect(more).to_be_hidden()
    expect(hits).to_have_count(9)
    expect(dialog).not_to_contain_text("Duplicate")
    expect(hits.last).to_contain_text("Matches some search terms")
    expect(hits.last).to_contain_text("time zone unknown")
    expect(hits.last).to_contain_text("…Search fragment")
    expect(group).to_have_text("Ask about first 8")
    expect(status).to_contain_text("Showing 9 matches")
    assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+2")
    hits.last.get_by_role("button", name="Ask about this").click()
    expect(prompt).to_have_value("/inbox all mine K0000000000000008: pages\n" + question)
    page.locator("#inbox-detach").click()
    inbox.click()
    query.fill("many")
    query.press("Enter")
    expect(status).to_contain_text("More below")
    for i in range(8):
        boxes.nth(i).check()
    expect(group).to_have_text("Ask about 8 selected")
    for index in range(1, 10):
        with page.expect_request(ENDPOINT) as request:
            more.click()
        assert request.value.post_data_json["page"] == index
        expect(hits).to_have_count((index + 1) * 8)
        expect(boxes.last).to_be_disabled()
    expect(more).to_be_hidden()
    expect(status).to_contain_text("Partial search")
    boxes.first.uncheck()
    boxes.last.check()
    expect(group).to_have_text("Ask about 8 selected")
    expect(boxes.first).to_be_disabled()
    reset.click()
    expect(boxes.first).to_be_enabled()
    expect(boxes.last).not_to_be_checked()
    expect(hits.last.get_by_role("button", name="Ask about this")).to_be_visible()
    expect(group).to_have_text("Ask about first 8")
    group.click()
    top = ",".join(f"K{i:016x}" for i in range(8))
    expect(prompt).to_have_value("/inbox all all " + top + ": many\n" + question)
    expect(page.locator("#inbox-draft-status")).to_contain_text("8 selected excerpts")
    page.locator("#inbox-detach").click()
    inbox.click()
    close.click()
    expect(query).to_have_value("")
    expect(prompt).to_have_value(question)
    prompt.fill("/build Create a test file")
    inbox.click()
    query.fill("bounded")
    search.click()
    hits.get_by_role("button", name="Ask about this").click()
    expect(status).to_contain_text("clear the other command")
    close.click()
    expect(prompt).to_have_value("/build Create a test file")
    check_library(page)
    assert not f.provider.received and f.provider.embedding_calls == 0
    assert not errors, errors


def check_library(page):
    open_workspace(page, "library")
    query = page.locator("#knowledge-query")
    submit = page.locator("#continuity-search button[type=submit]")
    results = page.locator("#knowledge-results")
    cards = results.locator("article")
    query.fill("Maple")
    page.locator("#library-options summary").click()
    page.locator("#knowledge-platform").fill("Instagram")
    with page.expect_response(LIBRARY_SEARCH) as lookup:
        submit.click()
    assert lookup.value.request.post_data_json["filters"] == {"platform": "instagram"}
    expect(cards).to_have_count(2)
    query.fill("other")
    expect(cards).to_have_count(0)
    waiting = []
    page.route(LIBRARY_SEARCH, lambda route: waiting.append(route))
    with page.expect_request(LIBRARY_SEARCH):
        submit.click()
    query.fill("Maple")
    expect(submit).to_be_enabled()
    with page.expect_request(LIBRARY_SEARCH):
        submit.click()
    with page.expect_response(LIBRARY_SEARCH):
        waiting.pop().fulfill(json=[dict(lookup.value.json()[0], search_limited=True)])
    expect(cards).to_have_count(1)
    expect(results).to_contain_text("Partial search")
    with page.expect_response(LIBRARY_SEARCH):
        waiting.pop().fulfill(json=[])
    expect(cards).to_have_count(1)
    cards.get_by_role("button", name="Focus this conversation").click()
    expect(cards).to_have_count(0)
    expect(page.locator("#knowledge-thread_id")).not_to_have_value("")
    expect(submit).to_be_enabled()


def main():
    cache = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": cache}),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        for w in (1366, 320):
            f = WebTests()
            f.setUp()
            page = browser.new_page(
                viewport=dict(width=w, height=680), timezone_id="America/Chicago", locale="en-CA"
            )
            try:
                seed(f)
                check(page, f)
            finally:
                page.close()
                f.tearDown()
                f.doCleanups()
        browser.close()
    print("Inbox lookup and one-turn draft controls passed on desktop and mobile.")


if __name__ == "__main__":
    main()
