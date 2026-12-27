"""Completed Chat replies support a limited set of safe formatting, with raw storage intact."""

import os
import tempfile
from pathlib import Path
from threading import Event
from unittest.mock import patch

import test_release
from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright

FIRST = "Try **one check** with `foo.py`.\n"
CODE = 'print("<img src=x onerror=alert(1)>")\n# **literal** [Open appearance]\n'
ANSWER = FIRST + "```python\n" + CODE + "```\n[read](https://example.org)"
PROMPT = "Print **a little** `plain` text with an example."


def check_dom(page):
    assert page.evaluate(
        r"""() => {
          function saved(content,{role='assistant',metadata={},status='complete',mode='model'}={}){
            const target=document.createDocumentFragment();
            renderTranscriptMessages({
              turns:[{id:1,status,route:{response_mode:mode}}],
              messages:[{id:1,turn_id:1,role,metadata,content}]
            },target);
            return target.querySelector('.message-body')||target.querySelector('pre');
          }
          const sample='Start **bold** `<b>inline</b>`\n';
          for(const input of [
            '**partial','`unfinished','before **bold** with `broken',
            'malformed ** two**','****','```js\nhello','```<img>\nhi\n```',
            '**two\nlines**', 'escaped \\**text**', '`'.repeat(5000),
            '**x** '.repeat(129), '**x**'+'x'.repeat(65536)
          ]){
            const el=saved(input);
            if(el.childElementCount||el.textContent!==input)throw Error('Malformed or long reply');
          }
          for(const options of [
            {role:'tool'},{role:'user'},{metadata:{partial:true}},{status:'running'},
            {status:'cancelled'},{metadata:{tool_calls:[{}]}},{mode:'approved_memory'}
          ]){
            const el=saved(sample,options);
            if(el.childElementCount||el.textContent!==sample)throw Error('Unexpected formatting');
          }
          for(const input of ['```c++\r\n**a**\r\n```', '```\n<iframe>\n```\n\n```js\n1\n```']){
            const el=saved(input);
            if(el.textContent!==input||!el.querySelector('pre.reply-fence > code')||
               el.querySelector('strong,img,iframe,button,a'))throw Error('Fence failure');
          }
          const web=saved(sample+'**[bad](https://example.org)**',{mode:'web_search'});
          if(!web.querySelector('strong')||web.querySelector('a,img,b'))throw Error('Unsafe web reply');
          const mixed=saved('`[Open appearance]` and [Open appearance]');
          return mixed.querySelectorAll('button.chat-appearance').length===1 &&
            mixed.querySelector('.reply-code').textContent==='[Open appearance]';
        }"""
    )


def check(browser, width):
    fixture = test_release.WebTests()
    fixture.setUp()
    page = browser.new_page(viewport={"width": width, "height": 800})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on(
        "request",
        lambda req: (
            errors.append("External request")
            if not req.url.startswith(fixture.server.origin + "/")
            else None
        ),
    )
    page.set_default_timeout(9000)
    finish = Event()

    def reply(*args, **kwargs):
        yield {"message": {"content": FIRST}}
        assert finish.wait(12)
        yield {"message": {"content": ANSWER[len(FIRST) :]}, "done": True}

    try:
        page.route("**/api/agents", lambda r: r.fulfill(json={"agents": [], "job": None}))
        with patch.object(fixture.provider, "chat_stream", side_effect=reply):
            page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
            open_workspace(page, "chat")
            page.locator("#prompt").fill(PROMPT)
            page.locator("#send").click()
            bubble = page.locator("#messages .assistant .message-body").last
            expect(bubble).to_contain_text("**one check**")
            expect(bubble.locator("strong,code,pre")).to_have_count(0)
            finish.set()
            expect(bubble.locator("strong.reply-bold")).to_have_text("one check")
            cid = page.evaluate("state.conversation")
            assert fixture.db.transcript(cid)["messages"][-1]["content"] == ANSWER
            for reopened in (False, True):
                if reopened:
                    page.evaluate("id=>openConversation(id)", cid)
                expect(bubble.locator(".reply-code")).to_have_text("foo.py")
                expect(bubble.locator(".reply-fence code")).to_have_text(CODE)
                expect(bubble.locator("a,img,button")).to_have_count(0)
                assert bubble.text_content() == ANSWER
                assert "**" not in bubble.locator("strong").inner_text()
                assert "`" not in bubble.inner_text()
                question = page.locator("#messages .user .message-body").last
                assert question.text_content() == PROMPT
                expect(question.locator("strong,code")).to_have_count(0)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            check_dom(page)
            assert not errors, errors
    finally:
        finish.set()
        page.close()
        fixture.tearDown()
        fixture.doCleanups()


if __name__ == "__main__":
    browsers = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": browsers}),
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
    ):
        for width in (1366, 320):
            check(browser, width)
    print("Safe completed reply formatting passed on desktop and phone.")
