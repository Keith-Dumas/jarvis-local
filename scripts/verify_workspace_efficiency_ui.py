"""Check lazy panel loads, editor identity, stale replies and hidden-tab polls."""

import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from showcase import demo_server


def exercise(browser, server):
    page = browser.new_page(service_workers="block")
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route(
        "**/*",
        lambda r: r.continue_() if r.request.url.startswith(server.origin + "/") else r.abort(),
    )
    page.clock.install()
    page.add_init_script(
        "sessionStorage.setItem('jarvis-token'," + json.dumps(server.app.token) + ");"
        """window.calls=[];
        const request=window.fetch;
        window.fetch=(path,...rest)=>{
          if(typeof path==='string'&&path.startsWith('/api/'))calls.push(path.split('?')[0].slice(5));
          return request(path,...rest);
        };
        window.tabHidden=hidden=>{
          Object.defineProperty(document,'hidden',{value:hidden,configurable:true});
          document.dispatchEvent(new Event('visibilitychange'));
        };"""
    )
    page.goto(server.origin)

    def calls():
        return page.evaluate("calls.splice(0)")

    def hide_and_return():
        # A focus refresh queued just before leaving must not poll a hidden tab.
        page.evaluate("() => { window.dispatchEvent(new Event('focus')); tabHidden(true); }")
        page.clock.fast_forward(60000)
        assert calls() == []
        page.evaluate("tabHidden(false)")
        # Flush the debounced reasoning preference check in this assertion window.
        page.clock.fast_forward(100)

    expect(page.locator("#home-content .home-metrics")).to_be_visible()
    assert calls() == ["status", "dashboard"]
    expect(page.locator("#memory-form button")).to_be_disabled()
    page.evaluate("selectWorkspace('chat')")
    expect(page.locator("#conversation-items button")).to_have_count(3)
    assert sorted(calls()) == ["conversations", "model-state"]
    page.evaluate("""() => {
      const source={source_id:"K1234567890abcdef",text:"Saved text",title:"Sample excerpt"};
      showSources([source,source]);
    }""")
    expect(page.locator("#turn-sources .card")).to_have_count(0)
    page.get_by_role("button", name="Conversation sources", exact=True).click()
    expect(page.locator("#turn-sources .card")).to_have_count(1)
    expect(page.locator("#turn-sources")).to_contain_text("Sample excerpt")
    expect(page.locator("#documents")).not_to_be_empty()
    assert calls() == ["sources"]
    page.locator("#context-close").click()
    page.evaluate("selectMemorySection('approved')")
    card = page.locator('[data-memory-key="profile.name"]')
    expect(card).to_be_visible()
    assert calls() == ["memory-snapshot"]
    original = card.element_handle()
    page.clock.fast_forward(8500)
    page.wait_for_function("()=>!memoryLoading")
    assert calls() == ["memory-snapshot"]
    assert original.evaluate("el=>el.isConnected")
    draft = card.locator("textarea")
    draft.fill("Local unsaved edit")
    server.app.agent.database.upsert_memory("notes.format", "Fictional memo", "demo")
    hide_and_return()
    expect(page.locator('[data-memory-key="notes.format"] p').first).to_have_text("Fictional memo")
    expect(draft).to_have_value("Local unsaved edit")
    assert sorted(calls()) == ["memory-snapshot", "reasoning"]

    # A late read cannot replace the value or review token of a newer read.
    page.evaluate("""() => {
      const read=api;
      window.held=null;
      window.api=async(path,body)=>{
        const result=await read(path,body);
        if(path==='memory-snapshot'&&!window.held)
          await new Promise(resolve=>{window.held=resolve;});
        return result;
      };
      window.oldRequest=memories();
    }""")
    page.wait_for_function("()=>typeof window.held==='function'")
    server.app.agent.database.upsert_memory("notes.format", "Newer memo", "demo")
    page.evaluate("memories()")
    page.evaluate("()=>{window.held();return window.oldRequest;}")
    expect(page.locator('[data-memory-key="notes.format"] p').first).to_have_text("Newer memo")
    assert calls() == ["memory-snapshot", "memory-snapshot"]
    page.evaluate("selectLibrarySection('search')")
    expect(page.locator("#knowledge-project option")).to_have_count(3)
    expect(page.locator("#record-project_id option")).to_have_count(3)
    expect(page.locator("#import-records .card").first).to_be_visible()
    assert calls().count("projects/list") == 1
    page.evaluate("selectLibrarySection('notes')")
    expect(page.locator("#continuity-summaries")).not_to_be_empty()
    assert calls() == ["continuity/state"]
    page.evaluate("selectActivitySection('jobs')")
    expect(page.locator("#health-status")).not_to_be_empty()
    assert sorted(calls()) == ["continuity/state", "health"]
    hide_and_return()
    assert sorted(calls()) == ["continuity/state", "health", "reasoning"]
    page.evaluate("selectMemorySection('approved')")
    expect(draft).to_have_value("Local unsaved edit")
    assert not errors, errors
    page.close()


def main():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        with (
            patch.dict(os.environ, {"HOME": tmp, "PATH": os.defpath}, clear=True),
            demo_server(Path(tmp)) as server,
        ):
            exercise(browser, server)
        browser.close()
    print(
        "Verified lazy panel requests, stable editors, stale response handling and tab suspension."
    )


if __name__ == "__main__":
    main()
