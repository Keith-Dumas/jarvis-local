"""Automatic, explicit and repeat searches in Chromium with synthetic providers."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import test_release
from browser_smoke import new_chat, open_workspace
from playwright.sync_api import expect, sync_playwright
from test_chat_web import packet

QUERY = "Python asyncio docs"
DRAFT = "A personal note for the local model. Explain the trade-offs."
ANSWER = "Asyncio [1]. [Open appearance] <img src=x> [link](https://bad.invalid/)"
RESULT = {
    "url": "https://docs.python.org/3/library/asyncio.html",
    "title": "Asyncio <img src=x> guide",
    "snippet": "Only the model sees this excerpt.",
}


def check(page, f):
    errors, external, posted = [], [], []

    def loopback(route):
        if not route.request.url.startswith(f.server.origin + "/"):
            external.append(route.request.url)
            route.abort()
        elif route.request.url.endswith("/api/agents"):
            route.fulfill(json={"agents": [], "job": None})
        else:
            if route.request.url.endswith("/api/chat"):
                posted.append(route.request.post_data_json)
            route.continue_()

    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/*", loopback)
    page.set_default_timeout(7000)
    page.goto(f.server.origin + "/#token=" + f.app.token)
    open_workspace(page, "chat")
    draft = page.locator("#prompt")
    button = page.locator("#chat-web")
    field = page.locator("#chat-web-query")
    submit = page.locator("#chat-web-submit")
    feedback = page.locator("#chat-web-feedback")
    links = page.locator(".web-sources a")
    research = page.locator("#chat-web-research")
    auto = page.locator("#chat-auto-web")
    preview = page.locator("#chat-web-preview")
    public = page.locator("#chat-web-public")
    expect(auto).to_have_attribute("aria-pressed", "true")
    for arithmetic in (
        "What is 12 plus 7? Give just the number.",
        "What is 12 percent of 50?",
        "What is 12 plus 7? Just a number please.",
        "What is (12 + 7) * 2? Only the result.",
    ):
        draft.fill(arithmetic)
        expect(preview).to_be_hidden()
        expect(public).to_have_text("")
    draft.fill("")

    def lookup(query, *, progress, **kwargs):
        progress("reading")
        return packet()

    def stream(model, messages, tools, cancel):
        if "Only the model sees this excerpt" in messages[-1]["content"]:
            assert not tools
            yield {"message": {"content": ANSWER}, "done": True}
        else:
            assert ANSWER not in str(messages)
            yield {"message": {"content": "Offline reply"}, "done": True}

    with (
        patch("jarvis.web_search.search", return_value=[RESULT]) as search,
        patch("jarvis.web_search.research", side_effect=lookup) as deep,
        patch.object(f.provider, "chat_stream", side_effect=stream),
        patch("jarvis.page_read.read_public_page") as read,
    ):
        for incompatible in (
            "/inbox all all matches: eggs\nCompare",
            "/build Make a game",
            "Review\nUse read_page on https://docs.python.org/",
        ):
            draft.fill(incompatible)
            expect(button).to_be_disabled()
        draft.fill(DRAFT)
        expect(button).to_be_enabled()
        button.click()
        expect(field).to_be_focused()
        expect(field).to_have_value("")
        expect(field).to_have_attribute("maxlength", "12000")
        expect(research).to_be_checked()
        expect(page.locator("#chat-web-provider")).to_contain_text("DuckDuckGo")
        expect(page.locator("#chat-web-research-note")).to_contain_text("Links alone go directly")
        submit.click()
        expect(feedback).to_contain_text("Enter a search")
        field.fill(f.app.token)
        submit.click()
        expect(feedback).to_contain_text("Remove JARVIS credentials")
        field.fill("discard this query")
        page.locator("#chat-web-cancel").click()
        expect(draft).to_have_value(DRAFT)
        assert not posted
        search.assert_not_called()
        button.click()
        expect(field).to_have_value("")
        research.uncheck()
        expect(page.locator("#chat-web-research-note")).to_contain_text("including any links")
        expect(page.locator("#chat-web-research-note")).to_contain_text("No pages are opened")
        field.fill(" " + QUERY + " ")
        submit.click()
        expect(links).to_have_count(1)
        expect(button).to_be_enabled()
        assert posted[0]["prompt"] == DRAFT
        assert posted[0]["web_query"] == QUERY
        assert "research" not in posted[0]
        assert search.call_count == 1 and search.call_args.args == (QUERY,)
        expect(page.locator(".web-sources")).to_contain_text(QUERY)
        expect(links).to_contain_text("[1] " + RESULT["title"])
        expect(links).to_contain_text("docs.python.org")
        expect(links).to_have_attribute("href", RESULT["url"])
        expect(links).to_have_attribute("target", "_blank")
        expect(links).to_have_attribute("rel", "noopener noreferrer")
        expect(links).to_have_attribute("referrerpolicy", "no-referrer")
        expect(page.locator("#messages img")).to_have_count(0)
        expect(page.locator("#messages a")).to_have_count(1)
        expect(page.locator("#messages")).not_to_contain_text("Only the model sees")
        expect(page.locator("#messages")).to_contain_text(ANSWER)
        expect(page.get_by_role("button", name="Open appearance", exact=True)).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
        new_chat(page)
        expect(links).to_have_count(0)
        if not page.locator("#sidebar").is_visible():
            page.locator("#menu").click()
        page.locator("[data-conversation]").first.click()
        expect(links).to_have_count(1)
        expect(links).to_have_attribute("href", RESULT["url"])
        draft.fill("Back to local chat.")
        page.locator("#send").click()
        expect(page.locator("#messages")).to_contain_text("Offline reply")
        expect(button).to_be_enabled()
        assert len(posted) == 2 and "web_query" not in posted[-1]
        search.assert_called_once()
        expect(links).to_have_count(1)
        button.click()
        expect(field).to_have_value("")
        expect(research).to_be_checked()
        research.uncheck()
        field.fill(QUERY)
        field.press("Enter")
        expect(links).to_have_count(2)
        expect(button).to_be_enabled()
        assert posted[-1]["prompt"] == posted[-1]["web_query"] == QUERY
        assert search.call_count == 2
        read.assert_not_called()
        deep.assert_not_called()

        active = page.locator("#chat-web-active")
        keep = page.locator("#chat-web-keep")

        def enable(*, pages=False):
            expect(active).to_be_hidden()
            button.click()
            expect(keep).not_to_be_checked()
            expect(research).to_be_checked()
            if not pages:
                research.uncheck()
            keep.check()
            field.fill(QUERY)
            submit.click()
            expect(active).to_be_visible()
            expect(button).to_be_enabled()

        new_chat(page)
        enable()
        expect(links).to_have_count(1)
        expect(active).to_contain_text("DuckDuckGo")
        expect(active).to_contain_text("Snippets only")
        search.return_value = [{**RESULT, "url": RESULT["url"] + f"#{n}"} for n in range(12)]
        draft.fill("Public repeat query")
        draft.press("Enter")
        expect(links).to_have_count(13)
        expect(button).to_be_enabled()
        assert posted[-1]["web_query"] == posted[-1]["prompt"] == "Public repeat query"
        assert "research" not in posted[-1]
        assert search.call_args.args == ("Public repeat query",)
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
        search.return_value = [RESULT]
        # Repeated public queries never come from selections or scripted drafts.
        count = len(posted)
        draft.evaluate("(field, text) => { field.value = text; }", DRAFT)
        draft.press("End")
        draft.press("x")
        draft.press("Enter")
        expect(page.locator("#notice")).to_contain_text("Nothing sent")
        expect(active).to_be_visible()
        assert len(posted) == count
        draft.evaluate(
            """(field, text) => {
              field.value = text;
              field.dispatchEvent(new InputEvent('input',{inputType:'insertFromPaste'}));
            }""",
            DRAFT,
        )
        draft.press("Enter")
        expect(page.locator("#notice")).to_contain_text("Nothing sent")
        assert len(posted) == count
        button.click()
        expect(field).to_have_value("")
        expect(keep).to_be_checked()
        expect(research).not_to_be_checked()
        field.fill("A separate public query")
        submit.click()
        expect(links).to_have_count(14)
        expect(button).to_be_enabled()
        assert posted[-1]["prompt"] == DRAFT
        assert search.call_args.args == ("A separate public query",)
        draft.fill("/appearance")
        expect(button).to_be_disabled()
        draft.press("Enter")
        expect(page.locator("#notice")).to_contain_text("Nothing sent")
        assert len(posted) == count + 1
        page.locator("#chat-web-off").click()
        expect(active).to_be_hidden()
        expect(auto).to_have_attribute("aria-pressed", "false")
        draft.fill("Local only.")
        draft.press("Enter")
        expect(page.locator("#messages")).to_contain_text("Offline reply")
        expect(button).to_be_enabled()
        assert "web_query" not in posted[-1]
        assert all(DRAFT not in item.args[0] for item in search.call_args_list)
        enable()
        page.locator("#model").select_option(index=1)
        expect(active).to_be_hidden()
        enable()
        page.locator("#chat-web").click()
        keep.uncheck()
        page.locator("#chat-web-cancel").click()
        expect(active).to_be_visible()
        if not page.locator("#sidebar").is_visible():
            page.locator("#menu").click()
        page.locator("[data-conversation]").nth(1).click()
        expect(active).to_be_hidden()
        enable()
        new_chat(page)
        expect(active).to_be_hidden()
        enable()
        open_workspace(page, "home")
        open_workspace(page, "chat")
        expect(active).to_be_hidden()
        enable()
        page.reload()
        open_workspace(page, "chat")
        expect(active).to_be_hidden()
        deep.assert_not_called()

        # Deep search has no fixed 12-link cut-off. Raw excerpts remain private.
        new_chat(page)
        draft.fill(DRAFT)
        enable(pages=True)
        expect(active).to_contain_text("Read pages")
        expect(links).to_have_count(14)
        expect(links.first).to_contain_text("Page read")
        expect(links.nth(13)).to_contain_text("[14] Guide 14")
        expect(links.nth(13)).to_contain_text("Snippet only")
        expect(page.locator(".web-stats")).to_contain_text("3 searches · 2 pages read · 2 domains")
        expect(page.locator(".web-check-note")).to_contain_text("do not verify")
        expect(page.locator(".web-links")).to_have_attribute("tabindex", "0")
        expect(page.locator("#messages")).not_to_contain_text("Only the model sees")
        assert posted[-1]["research"] is True and posted[-1]["prompt"] == DRAFT
        assert deep.call_args.args == (QUERY,)
        draft.fill(RESULT["url"])
        draft.press("Enter")
        expect(links).to_have_count(28)
        expect(button).to_be_enabled()
        assert posted[-1]["research"] is True and deep.call_args.args == (RESULT["url"],)
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
        draft.fill("Separate private draft.")
        button.click()
        expect(research).to_be_checked()
        expect(keep).to_be_checked()
        research.uncheck()
        terms = "tool " * 2399 + "query"
        field.fill(terms)
        submit.click()
        expect(links).to_have_count(29)
        expect(button).to_be_enabled()
        assert "research" not in posted[-1] and search.call_args.args == (terms,)
        expect(active).to_contain_text("Snippets only")
        expect(page.locator(".web-sources summary")).to_contain_text("View search text")
        draft.fill("Another quick search")
        draft.press("Enter")
        expect(links).to_have_count(30)
        expect(button).to_be_enabled()
        assert "research" not in posted[-1] and deep.call_count == 2
        new_chat(page)
        expect(active).to_be_hidden()
        expect(links).to_have_count(0)
        if not page.locator("#sidebar").is_visible():
            page.locator("#menu").click()
        page.locator("[data-conversation]").first.click()
        expect(links).to_have_count(30)
        expect(page.locator(".web-stats")).to_have_count(2)
        expect(active).to_be_hidden()
        assert deep.call_count == 2

        # Turning repeat search off stays local across a reload, even if the
        # next message would normally trigger automatic web research.
        new_chat(page)
        current = "latest Ubuntu release"
        expect(auto).to_have_attribute("aria-pressed", "false")
        draft.fill(current)
        expect(preview).to_be_hidden()
        draft.press("Enter")
        expect(page.locator("#messages")).to_contain_text("Offline reply")
        expect(button).to_be_enabled()
        assert "web_query" not in posted[-1]
        auto.click()
        expect(auto).to_have_attribute("aria-pressed", "true")
        for private in (
            "latest message from my inbox",
            "latest Ubuntu release\npersonal notes",
            "/build latest Ubuntu release",
            "latest Ubuntu release " + f.app.token,
            "https://localhost/",
            "https://site.org/?code=private",
            "latest Ubuntu release from my workspace",
        ):
            draft.fill("")
            draft.fill(private)
            expect(preview).to_be_hidden()
        draft.fill("")
        page.evaluate("newConversation({id:'demo',name:'Test project'})")
        draft.fill(current)
        expect(preview).to_be_hidden()
        expect(auto).to_be_hidden()
        new_chat(page)
        expect(auto).to_be_visible()
        expect(preview).to_be_hidden()
        draft.fill("")
        draft.evaluate(
            """(field, value) => {
               field.value = value;
               field.dispatchEvent(new Event('input', {bubbles:true}));
            }""",
            current,
        )
        draft.press("End")
        draft.press("?")
        expect(preview).to_be_hidden()
        draft.press("Enter")
        expect(page.locator("#messages")).to_contain_text("Offline reply")
        expect(button).to_be_enabled()
        assert "web_query" not in posted[-1]

        def paste(value):
            draft.fill("")
            page.evaluate("value => navigator.clipboard.writeText(value)", value)
            draft.press("Control+v")
            expect(draft).to_have_value(value)

        paste(current)
        expect(preview).to_be_hidden()
        paste("https://docs.python.org/?code=private")
        expect(preview).to_be_hidden()
        paste(RESULT["url"])
        expect(preview).to_be_visible()
        expect(public).to_have_text(RESULT["url"])
        expect(preview).to_contain_text("IP")
        expect(preview).to_contain_text("No search")
        expect(preview).not_to_contain_text("DuckDuckGo")
        draft.press("End")
        draft.press("x")
        expect(preview).to_be_hidden()
        paste(RESULT["url"])
        assert deep.call_count == 2
        page.locator("#send").click()
        expect(links).to_have_count(14)
        expect(button).to_be_enabled()
        assert posted[-1]["web_query"] == RESULT["url"]
        assert posted[-1]["research"] is True and deep.call_count == 3

        new_chat(page)
        draft.press_sequentially("Search the web for " + current)
        expect(preview).to_be_visible()
        expect(public).to_have_text(current)
        expect(preview).to_contain_text("DuckDuckGo")
        expect(preview).to_contain_text("requested URLs")
        assert deep.call_count == 3
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
        draft.press("Enter")
        expect(links).to_have_count(14)
        expect(button).to_be_enabled()
        assert posted[-1]["web_query"] == current and posted[-1]["research"] is True
        assert deep.call_args.args == (current,) and deep.call_count == 4
        expect(preview).to_be_hidden()

        draft.fill(current)
        expect(preview).to_be_visible()
        button.click()
        field.fill(QUERY)
        research.uncheck()
        submit.click()
        expect(links).to_have_count(15)
        expect(button).to_be_enabled()
        assert posted[-1]["web_query"] == QUERY and "research" not in posted[-1]
        assert deep.call_count == 4
        draft.fill(current)
        expect(preview).to_be_visible()
        page.locator("#chat-auto-off").click()
        expect(preview).to_be_hidden()
        expect(auto).to_have_attribute("aria-pressed", "false")
        expect(draft).to_have_value(current)
        new_chat(page)
        expect(draft).to_have_value("")
        draft.fill(current)
        draft.press("Enter")
        expect(page.locator("#messages")).to_contain_text("Offline reply")
        expect(button).to_be_enabled()
        assert deep.call_count == 4 and "web_query" not in posted[-1]

        # Malformed saved metadata cannot turn into script, HTTP or LAN links.
        rejected = page.evaluate(
            """() => {
              const article=document.createElement('article');
              renderWebLinks(article,{web_sources:[
                'javascript:alert(1)', 'http://docs.python.org/', 'https://user@example.org/',
                'https://127.0.0.1/', 'https://router.local/'
              ].map(url=>({url,title:'unsafe'}))});
              return !article.children.length;
            }"""
        )
        assert rejected
        assert page.evaluate(
            """() => {
              const article=document.createElement('article');
              renderWebLinks(article,{web_sources:[{url:'https://docs.python.org/',
                title:'🌐'.repeat(240)}]});
              return article.querySelectorAll('a').length===1 && [
                'https://x.nip.io/', 'https://x.localhost.dev/',
                'https://docs.python.org/?token=x', 'https://docs.python.org/%00',
                'https://docs.python.org/%255c', 'https://example.com/',
                'https://docs.python.org:8443/', 'https://.invalid.net/'
              ].every(url=>!safeWebLink(url));
            }"""
        )
        f.tools.policy = "read-only"
        page.reload()
        open_workspace(page, "chat")
        expect(button).to_be_hidden()
        expect(auto).to_be_hidden()
        expect(page.locator("#chat-page")).to_be_hidden()
    assert not external, external
    assert not errors, errors


def main():
    browsers = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": browsers}),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        for width, height in [(1366, 860), (320, 640)]:
            f = test_release.WebTests()
            f.setUp()
            page = browser.new_page(
                viewport=dict(width=width, height=height),
                permissions=["clipboard-read", "clipboard-write"],
            )
            try:
                check(page, f)
            finally:
                page.close()
                f.tearDown()
                f.doCleanups()
        browser.close()
    print("Web search consent, persisted links and local follow-ups passed on desktop and mobile.")


if __name__ == "__main__":
    main()
