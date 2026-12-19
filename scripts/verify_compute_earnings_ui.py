"""Exercise the actual Compute panel in an isolated browser without contacting a server."""

import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "src/jarvis/static"
# Stand-ins for the surrounding app, including its public API boundary. The test
# uses the real markup, styling, polling callbacks and Compute scripts.
BOOT = """
const $=id=>document.getElementById(id);
const state={token:'synthetic'};
function node(tag,text,cls){
  const e=document.createElement(tag);
  if(text!==undefined)e.textContent=text;
  if(cls)e.className=cls;
  return e;
}
function uiIcon(){return node('span')}
window.requests=[];
async function api(path,body){
  if(path==='compute'&&!body)return window.fixture;
  window.requests.push({path,body});
  if(window.marketMode==='reject')throw new Error('internal error /never/show');
  if(window.marketMode==='wait')return new Promise(resolve=>{window.release=resolve});
  return window.nextQuote;
}
"""


def sample(device, threads, rate, at):
    return dict(
        device=device,
        algorithm="RandomX (rx/0)",
        threads=threads,
        hashes_per_second=rate,
        at=at,
        elapsed_s=74,
        peak_cpu_c=46.5,
    )


def exercise(page):
    now = int(time.time()) - 2
    requests, errors = [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("request", lambda request: requests.append(request.url))
    page.route("**/*", lambda route: route.abort())
    page.set_default_timeout(3000)
    html = (STATIC / "index.html").read_text()
    assert html.index("/compute_earnings.js") < html.index("/compute.js")
    panel = html[html.index('<section id="compute-view"') : html.index('<section id="home-view"')]
    page.set_content(
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<div id="shell">' + panel.replace(" hidden>", ">", 1) + "</div>"
    )
    page.add_style_tag(path=STATIC / "style.css")
    page.add_script_tag(content=BOOT)
    page.add_script_tag(path=STATIC / "compute_earnings.js")
    page.add_script_tag(path=STATIC / "compute.js")

    base = sample("cedar", 6, 4000, now - 120)
    rates = [
        base,
        sample("cedar", 2, 2000, now - 60),
        sample("cedar", 6, 9000, now - 3600),  # Older duplicate must not win.
        dict(base, algorithm="zlib", device="other"),
        dict(base, algorithm="GPU copy", device="other"),
        dict(base, device="none", hashes_per_second=None),
        dict(base, device="negative", hashes_per_second=-1),
    ]
    data = {
        "devices": [
            dict(id="cedar", label="Cedar", kind="pc", state="offline"),
            dict(id="ash", label="Ash <svg>", kind="pc", state="offline"),
        ],
        "trial": {"state": "idle", "history": [], "eligible": []},
        "stopped": False,
        "benchmark": base,
    }
    page.evaluate("data=>{window.fixture=data; computeView.activate(true)}", data)
    root = page.locator("#compute-earnings")
    legacy = page.locator("#compute-estimate")
    expect(legacy).to_be_visible()
    expect(root).to_be_hidden()

    def poll():
        # Exercise both calculators in their production rendering order.
        page.evaluate(
            "data=>{window.fixture=data; document.dispatchEvent(new Event('visibilitychange'))}",
            data,
        )
        expect(page.locator("#compute-refresh")).to_be_enabled()

    def el(name):
        return page.locator("#earnings-" + name)

    def assert_layout():
        assert root.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
        assert not any(v in root.inner_text() for v in ("NaN", "Infinity", "undefined", "null"))

    data.update(rates=[], market=None)
    poll()
    expect(root).to_be_visible()
    expect(legacy).to_be_hidden()
    expect(root).to_contain_text("Run the RandomX benchmark")
    expect(root).to_contain_text("Offline tests earned CA$0.00")
    expect(root.locator("button")).to_be_hidden()
    data["rates"] = rates
    poll()
    chooser = root.get_by_label("Measured speed for Cedar")
    cedar = root.get_by_label("Include Cedar")
    expect(chooser).to_have_value("6")
    expect(chooser.locator("option")).to_have_count(2)
    expect(root.locator("select")).to_have_count(1)
    expect(cedar).to_be_checked()
    expect(root).to_contain_text("Fastest measured")
    expect(root).to_contain_text("Example rates")
    expect(el("gross")).to_have_text("CA$0.00585")
    expect(root).to_contain_text("0.585¢")
    expect(el("month")).to_have_text("CA$4.21")
    expect(el("note")).to_contain_text("Free electricity assumed")
    assert_layout()

    data["market"] = dict(price=500, network=3.6, at=now - 3700)
    poll()
    expect(root).to_contain_text("Stale rates")
    expect(el("gross")).to_have_text("CA$0.01000")
    jump = page.locator("#earnings-jump")
    expect(jump).to_contain_text("1.000¢")
    jump.click()
    expect(page.locator("#earnings-title")).to_be_focused()
    root.get_by_text("Compare a pool statement", exact=True).click()
    el("credit").fill("0.002")
    el("elapsed").fill("100")
    expect(el("observed")).to_contain_text("CA$0.01000")
    expect(root).to_contain_text("Offline tests earned CA$0.00")
    el("elapsed").fill("0")
    expect(el("observed")).to_contain_text("Enter the credited")
    el("credit").fill("0")
    el("elapsed").fill("100")
    expect(el("observed")).to_contain_text("CA$0.00000")
    expect(el("gross")).to_have_text("CA$0.01000")
    assert_layout()
    root.get_by_text("Compare a pool statement", exact=True).click()
    root.get_by_text("Edit rates, hours and costs", exact=True).click()
    expect(root).to_contain_text("CoinGecko")
    expect(root).to_contain_text("P2Pool")
    el("fee").fill("10")
    el("rejected").fill("20")
    el("hours").fill("12")
    expect(el("net")).to_have_text("CA$0.00720")
    expect(el("month")).to_have_text("CA$2.59")
    el("tariff").fill("0.2")
    expect(el("gross")).to_have_text("CA$0.01000")
    expect(el("net")).to_have_text("—")
    expect(el("month")).to_have_text("—")
    expect(el("note")).to_contain_text("wall power")
    el("watts").fill("50")
    expect(el("net")).to_have_text("−CA$0.00280")
    expect(el("month")).to_have_text("−CA$1.01")
    expect(el("net")).to_have_attribute("data-sign", "negative")
    el("hours").fill("0")
    expect(el("month")).to_have_text("CA$0.00")
    expect(root).to_contain_text("No payout")
    for name, value, original in (
        ("hours", "25", "12"),
        ("fee", "-1", "10"),
        ("rejected", "101", "20"),
        ("price", "0", "500"),
        ("network", "", "3.6"),
        ("watts", "0", "50"),
        ("tariff", "-0.1", "0.2"),
    ):
        el(name).fill(value)
        expect(el(name)).to_have_attribute("aria-invalid", "true")
        expect(el("month")).to_have_text("—")
        el(name).fill(original)
    expect(root).to_contain_text("Manual rates")
    assert_layout()
    el("price").focus()
    data["market"] = dict(price=650, network=7, at=now - 300)
    poll()
    expect(el("price")).to_be_focused()
    for name, value in (("price", "500"), ("network", "3.6"), ("watts", "50"), ("fee", "10")):
        expect(el(name)).to_have_value(value)

    rates.append(sample("ash", 4, 1500, now))
    poll()
    ash = root.get_by_label("Include Ash")
    expect(ash).not_to_be_checked()
    expect(root.locator("svg")).to_have_count(0)
    expect(root).to_contain_text("4,000 H/s")
    ash.check()
    expect(root).to_contain_text("5,500 H/s")
    chooser.select_option("2")
    expect(root).to_contain_text("3,500 H/s")
    expect(el("gross")).to_have_text("CA$0.00875")
    chooser.focus()
    rates.reverse()
    poll()
    expect(chooser).to_be_focused()
    expect(chooser).to_have_value("2")
    expect(ash).to_be_checked()
    expect(root).to_contain_text("3,500 H/s")
    rates[:] = [r for r in rates if r["threads"] != 2]
    poll()
    expect(cedar).not_to_be_checked()
    expect(root).to_contain_text("1,500 H/s")
    ash.uncheck()
    expect(el("net")).to_have_text("—")
    expect(el("gross")).to_have_text("—")
    expect(el("note")).to_contain_text("Select at least one PC")
    poll()
    expect(cedar).not_to_be_checked()
    cedar.check()
    assert page.evaluate("window.requests") == []

    refresh = root.get_by_role("button", name="Refresh rates")
    page.evaluate("window.marketMode='reject'")
    refresh.click()
    expect(root).to_contain_text("Rates unavailable")
    expect(root).not_to_contain_text("/never/show")
    expect(el("price")).to_have_value("500")
    page.evaluate("window.marketMode='wait'")
    refresh.click()
    expect(root.locator("button")).to_be_disabled()
    el("price").fill("510")
    page.evaluate("data=>window.release(data)", dict(price=700, network=8, at=now - 150))
    expect(refresh).to_be_enabled()
    expect(el("price")).to_have_value("510")
    page.evaluate(
        "q=>{window.marketMode='ok'; window.nextQuote=q}",
        dict(price=450, network=6, at=now - 170, payouts=dict(POL=0.09, SOL=90)),
    )
    refresh.click()
    expect(root).to_contain_text("Saved rates")
    expect(el("price")).to_have_value("450")
    expect(el("network")).to_have_value("6")
    expect(el("gross")).to_have_text("CA$0.00540")
    poll()  # A delayed poll with an older quote must not overwrite the explicit refresh.
    expect(el("price")).to_have_value("450")
    expect(el("hours")).to_have_value("12")
    expect(el("fee")).to_have_value("10")
    expect(el("watts")).to_have_value("50")
    # Expanded CPU samples belong to one worker. Count its selected result just once.
    data["devices"].append(
        dict(id="miner", label="Studio", kind="pc", state="offline", dedicated=True)
    )
    rates.extend([sample("miner", n, rate, now) for n, rate in [(8, 4000), (10, 4600), (12, 4800)]])
    poll()
    studio = root.get_by_label("Include Studio")
    expanded = root.get_by_label("Measured speed for Studio")
    expect(studio).not_to_be_checked()
    expect(root).to_contain_text("Studio · Mining only")
    expect(expanded).to_have_value("12")
    expect(expanded.locator("option")).to_have_count(3)
    expect(expanded.locator("option").first).to_contain_text("Fastest")
    cedar.uncheck()
    studio.check()
    expect(el("gross")).to_have_text("CA$0.00648")
    expanded.select_option("8")
    expect(el("gross")).to_have_text("CA$0.00540")
    expanded.select_option("10")
    expect(el("gross")).to_have_text("CA$0.00621")
    rates.append(sample("miner", 12, 5000, now + 1))
    poll()
    expect(expanded).to_have_value("10")
    expect(el("gross")).to_have_text("CA$0.00621")
    page.evaluate("document.documentElement.dataset.theme='light'")
    assert_layout()
    page.evaluate("window.computeEarnings.clear()")
    expect(root).to_be_hidden()
    poll()
    expect(root).to_be_visible()
    expect(ash).not_to_be_checked()
    expect(el("price")).to_have_value("450")
    assert page.evaluate("window.requests") == 3 * [
        {"path": "compute/market", "body": {"action": "refresh"}}
    ]
    assert not requests, requests
    assert not errors, errors


def main():
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        for width in (1366, 700, 390, 320):
            with browser.new_context(
                viewport={"width": width, "height": 880}, locale="en-CA", reduced_motion="reduce"
            ) as context:
                exercise(context.new_page())
    print("Verified offline CAD estimates, quote controls and worker selection at four widths.")


if __name__ == "__main__":
    main()
