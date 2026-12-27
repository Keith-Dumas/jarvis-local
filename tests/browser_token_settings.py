"""Optional Chromium regression checks with synthetic settings and no network."""

from pathlib import Path

from playwright.sync_api import expect, sync_playwright

SCRIPT = Path(__file__).parents[1] / "src/jarvis/static/tokens.js"
FIXTURE = """
const $=id=>document.getElementById(id);
function node(tag,text,cls){
 const el=document.createElement(tag);
 if(text!==undefined)el.textContent=text;
 if(cls)el.className=cls;
 return el;
}
const uiIcon=()=>node('span');
const state={busy:false};
function refreshPromptLimit(){}
function renderChatBudget(){}
function refreshModelPower(){}
const settings={
 models:['jarvis-qwen4:latest'],native_default:false,
 token_budget:{context_tokens:16384,response_tokens:1024},
 qwen4_budget:{context_tokens:131072,response_tokens:65536},
 qwen4_limit:1048576,qwen4_context_max:262144,
 hardware:{gpus:[]},token_recommendations:[],
 token_limits:{context_min:1024,context_max:131072,response_min:128,response_max:32768,
               qwen4_response_max:65536,qwen4_fit_above:32768}
};
let block=false,fail=false,writes=[],resolveLoad,rejectLoad;
async function api(path,body){
 if(body){writes.push(body);return {ok:true};}
 if(fail)throw new Error('Offline');
 if(!block)return settings;
 return new Promise((ok,bad)=>{resolveLoad=()=>ok(settings);rejectLoad=()=>bad(new Error('Offline'));});
}
"""


def check(browser, width):
    page = browser.new_page(viewport={"width": width, "height": 840})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda request: errors.append("Unexpected request " + request.url))
    page.set_content(
        '<select id="model"></select><span id="chat-model-icon"></span>'
        '<button id="chat-tokens"></button>'
    )
    page.add_script_tag(content=FIXTURE)
    page.add_script_tag(path=SCRIPT)
    page.evaluate("document.body.append(tokenSettings)")
    scope = page.locator("#token-scope")
    reply = page.locator("#response-token-budget")
    context = page.locator("#context-token-budget")
    estimate = page.get_by_role("button", name="Use Qwen 4 estimate")
    discard = page.get_by_role("button", name="Discard edits")
    save = page.get_by_role("button", name="Save allocation")
    result = page.locator("#token-settings-result")
    assert not page.locator("#token-budget-form :is(select,input,button):enabled").count()
    expect(page.locator("#check-capacity")).to_be_disabled()
    page.evaluate("async()=>{fail=true;await refreshTokenSettings().catch(()=>{});fail=false}")
    expect(scope).to_be_disabled()
    page.get_by_role("button", name="Retry").click()
    expect(scope).to_have_value("shared")
    expect(reply).to_have_value("1024")
    reply.fill("2300")
    page.once("dialog", lambda dialog: dialog.dismiss())
    estimate.click()
    expect(scope).to_have_value("shared")
    expect(reply).to_have_value("2300")
    page.once("dialog", lambda dialog: dialog.accept())
    estimate.click()
    expect(scope).to_have_value("qwen4")
    expect(context).to_have_value("262144")
    # The shared scope has a lower cap. The estimate must validate using
    # Qwen limits and preserve both saved and in-progress reply values.
    expect(reply).to_have_attribute("max", "65536")
    expect(reply).to_have_value("65536")
    reply.fill("50000")
    estimate.click()
    expect(reply).to_have_value("50000")
    page.evaluate("settings.qwen4_context_max=32768")
    estimate.click()
    expect(context).to_have_value("32768")
    expect(reply).to_have_value("50000")
    expect(page.locator("#token-room")).to_contain_text("below the context")
    save.click()
    assert not page.evaluate("writes")
    page.evaluate("settings.qwen4_context_max=262144")
    reply.fill("4096")
    estimate.click()
    expect(reply).to_have_value("4096")
    page.evaluate("block=true")
    discard.click()
    expect(reply).to_be_disabled()
    expect(save).to_be_disabled()
    page.evaluate("rejectLoad()")
    expect(reply).to_be_enabled()
    expect(reply).to_have_value("4096")
    expect(result).to_contain_text("Unsaved")
    page.evaluate("block=false")
    discard.click()
    expect(reply).to_have_value("65536")
    reply.fill("8192")
    context.fill("8192")
    save.click()
    expect(result).to_contain_text("below")
    assert not page.evaluate("writes")
    context.fill("65536")
    page.evaluate("fail=true")
    save.click()
    expect(result).to_contain_text("Saved")
    expect(page.locator("#token-settings-notice")).to_contain_text("Offline")
    assert page.evaluate("writes") == [
        dict(context_tokens=65536, response_tokens=8192, scope="qwen4")
    ]
    assert not errors, errors
    page.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1280, 390):
            check(browser, width)
            print(f"Token settings verified at {width}px")
        browser.close()
