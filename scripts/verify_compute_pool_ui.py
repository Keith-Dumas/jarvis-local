"""Synthetic pool UI checks. No backend, wallet, network, miner, or external endpoint."""

import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "src/jarvis/static"
ADDRESS = "0x" + "ab" * 20
SOL = "Ai9Y" * 11
TICKET = "fe" * 32
BOOT = """
const $=id=>document.getElementById(id),state={token:'ui-fixture'};
function node(tag,text,cls){
  const e=document.createElement(tag);
  if(text!==undefined)e.textContent=text;
  if(cls)e.className=cls;
  return e;
}
function uiIcon(){return node('span')}
Storage.prototype.setItem=()=>{throw new Error('Unexpected browser storage write')};
window.rateRequests=[];
async function api(path,body){
  if(path==='compute'&&!body)return window.fixture;
  if(path==='compute/market'){
    window.rateRequests.push(structuredClone(body));
    if(window.holdRates)return new Promise(resolve=>{window.releaseRates=()=>resolve(window.rates)});
    if(window.failRates)throw new Error('Untrusted error text');
    return window.rates;
  }
  if(path!=='compute/pool')throw new Error('Unexpected API');
  const result=await fakePool(body);
  if(window.hold)return new Promise(resolve=>{window.release=()=>resolve(result)});
  if(window.fail)throw new Error('Synthetic failure that must stay hidden');
  return result;
}
"""


def exercise(page, extended):
    errors, calls = [], []
    now = int(time.time())
    pc = dict(id="cedar", label="Cedar <svg>", expires=now + 86400)
    idle = dict(state="idle", eligible=[pc], detail="", device=None, coin=None)
    data = dict(
        devices=[dict(pc, kind="pc", state="online")],
        stopped=False,
        trial=dict(state="idle", eligible=[], history=[]),
        jobs=[],
    )
    running = dict(
        state="running",
        eligible=[],
        device="cedar",
        tag="0xabab…abab",
        coin="POL",
        threads=4,
        minutes=15,
        accepted=7,
        rejected=1,
        hashes_per_second=2480.5,
        seconds_left=812,
        detail="Synthetic test status",
    )
    review = dict(ticket=TICKET, expires=now + 600)

    def fake(body):
        calls.append(body)
        if body["action"] == "review":
            return review
        if body["action"] == "start":
            return running
        if body["action"] == "stop":
            return dict(idle, state="stopped", detail="Synthetic worker stopped")
        errors.append("Unexpected request")

    def refresh():
        page.evaluate("d=>{window.fixture=d; computeView.refresh()}", data)

    def no_destination():
        assert page.evaluate(
            """values=>values.every(value=>!document.body.textContent.includes(value)
            &&![...document.querySelectorAll('input')].some(i=>i.value.includes(value))
            &&!location.href.includes(value)&&!JSON.stringify(history.state).includes(value))""",
            [ADDRESS, SOL],
        )
        assert TICKET not in page.locator("body").inner_text()

    page.route("**/*", lambda route: route.abort())
    page.on("request", lambda request: errors.append("Network request"))
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("console", lambda msg: errors.append("Unexpected console output"))
    page.set_default_timeout(3500)
    page.expose_function("fakePool", fake)
    html = (STATIC / "index.html").read_text()
    assert html.index("/compute_pool.js") < html.index("/compute.js")
    section = html[html.index('<section id="compute-view"') : html.index('<section id="home-view"')]
    page.set_content(
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<div id="shell">' + section.replace(" hidden>", ">", 1) + "</div>"
    )
    page.add_style_tag(path=STATIC / "style.css")
    page.add_script_tag(content=BOOT)
    page.add_script_tag(path=STATIC / "compute_pool.js")
    page.add_script_tag(path=STATIC / "compute.js")
    page.evaluate("d=>{window.fixture=d; computeView.activate(true)}", data)
    panel = page.locator("#compute-pool")
    setup = panel.locator("summary")
    address = panel.locator("#pool-address")
    submit = panel.locator("#pool-review")
    start = panel.locator("#pool-start")
    stop = panel.locator("#pool-stop")
    destination = panel.locator("#pool-destination")
    expect(panel).to_be_hidden()
    data["pool"] = dict(idle, eligible=[])
    refresh()
    expect(panel).to_contain_text("No eligible worker")
    expect(setup).to_be_hidden()
    data["pool"] = idle
    refresh()
    setup.click()
    coin = panel.locator("#pool-coin")
    expect(coin).to_have_value("POL")
    gpu = panel.locator("#pool-gpu")
    expect(gpu).to_be_hidden()
    select = panel.locator("#pool-device")
    select.select_option("cedar")
    expect(panel).to_contain_text("Wallet → More → Deposit → POL on Polygon PoS → Continue → Copy")
    expect(panel).to_contain_text("3 POL")
    data["rates"] = [
        dict(device="cedar", threads=4, algorithm="RandomX (rx/0)", hashes_per_second=3000)
    ]
    data["market"] = dict(at=now - 5, price=500, network=6, payouts=dict(POL=0.09, SOL=90))
    refresh()
    projection = panel.locator("#pool-estimate")
    expect(projection).to_contain_text("CA$0.00450/hour")
    expect(projection).to_contain_text("60 active hours")
    data["market"]["at"] = now - 3800
    refresh()
    expect(projection).to_contain_text("Refresh rates")
    data["market"]["at"] = now - 1
    refresh()
    expect(projection).to_contain_text("60 active hours")
    expect(panel.locator("#pool-threads")).to_have_value("4")
    expect(panel.locator("#pool-minutes")).to_have_value("15")
    expect(panel.locator("svg")).to_have_count(0)
    expect(address).to_have_attribute("autocomplete", "off")
    assert panel.locator("a").evaluate_all(
        "links=>links.every(a=>a.rel.includes('noreferrer')&&a.target==='_blank')"
    )
    assert panel.locator("a").evaluate_all("links=>links.map(a=>a.href)") == [
        "https://unmineable.com/coins/POL",
        "https://unmineable.com/support/article/term-and-conditions-platform-usage",
    ]
    expect(panel).to_contain_text("separate developer connection")
    expect(submit).to_be_disabled()
    for invalid in [
        "0x" + "0" * 40,
        ADDRESS[:-1],
        ADDRESS + "f" * 24,
        "f" * 64,
        "example words",
        " " + ADDRESS,
        ADDRESS + " ",
    ]:
        address.fill(invalid)
        expect(submit).to_be_disabled()
    address.fill(ADDRESS)
    address.press("Enter")
    expect(submit).to_be_enabled()
    assert not calls
    submit.click()
    expect(destination).to_have_text(ADDRESS)
    expect(start).to_be_disabled()
    expect(address).to_have_value("")
    assert calls == [
        dict(action="review", device="cedar", coin="POL", address=ADDRESS, threads=4, minutes=15)
    ]
    expect(panel).to_contain_text("self-signed")
    expect(panel).to_contain_text("on first use")
    expect(panel).to_contain_text("pool dashboard")
    expect(panel).to_contain_text("US person")
    checks = panel.get_by_role("checkbox")
    expect(checks).to_have_count(3)
    for i in range(3):
        checks.nth(i).check()
        if i < 2:
            expect(start).to_be_disabled()
    expect(start).to_be_enabled()
    for i in range(3):
        checks.nth(i).uncheck()
        expect(start).to_be_disabled()
        checks.nth(i).check()
    refresh()
    expect(start).to_be_enabled()
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    page.evaluate("window.hold=true")
    start.click()
    page.wait_for_function("typeof window.release==='function'")
    no_destination()
    assert calls[-1] == dict(action="start", ticket=TICKET, confirmed=True)
    data["pool"] = running
    page.evaluate(
        "d=>{window.fixture=d;window.hold=false;window.release();delete window.release}", data
    )
    expect(stop).to_be_enabled()
    expect(panel).to_contain_text("2,480.5 H/s")
    expect(panel).to_contain_text("13m 32s")
    expect(panel).to_contain_text("0xabab…abab")
    expect(panel.locator("dd")).to_have_text(["13m 32s", "2,480.5 H/s", "7", "1"])
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    no_destination()
    data["pool"] = dict(running, tag=ADDRESS, detail="Do not echo " + ADDRESS)
    refresh()
    no_destination()
    page.evaluate("window.computePool.clear()")
    expect(panel).to_contain_text("Unconfirmed")
    expect(stop).to_be_enabled()
    data["pool"] = idle
    page.evaluate("d=>{window.fixture=d}", data)
    stop.click()
    expect(stop).to_be_hidden()
    assert calls[-1] == {"action": "stop"}
    assert [c["action"] for c in calls] == ["review", "start", "stop"]
    # Only a dedicated worker can use expanded CPU choices. A lower limit cancels a stale review.
    setup.click()
    dedicated = dict(
        pc, id="miner", label="Dedicated", dedicated=True, max_threads=12, recommended_threads=12
    )
    data["rates"].extend(
        [
            dict(device="miner", threads=n, algorithm="RandomX (rx/0)", hashes_per_second=rate)
            for n, rate in [(8, 4000), (10, 5000), (12, 4500)]
        ]
    )
    data["pool"] = dict(idle, eligible=[pc, dedicated])
    refresh()
    select.select_option("miner")
    picker = panel.locator("#pool-threads")
    expect(picker).to_have_value("12")
    expect(picker.locator("option")).to_have_count(6)
    expect(panel).to_contain_text("Mining only")
    expect(projection).to_contain_text("CA$0.00675/hour")
    picker.select_option("10")
    dedicated.update(recommended_threads=8)
    refresh()
    expect(picker).to_have_value("10")
    expect(projection).to_contain_text("CA$0.00750/hour")
    address.fill(ADDRESS)
    submit.click()
    expect(destination).to_have_text(ADDRESS)
    assert calls[-1]["threads"] == 10 and calls[-1]["device"] == "miner"
    for i in range(3):
        checks.nth(i).check()
    expect(start).to_be_enabled()
    refresh()
    expect(start).to_be_enabled()
    dedicated.update(max_threads=8)
    refresh()
    expect(start).to_be_hidden()
    expect(panel).to_contain_text("CPU limit changed")
    expect(picker).to_have_value("8")
    expect(picker.locator("option")).to_have_count(4)
    expect(projection).to_contain_text("CA$0.00600/hour")
    no_destination()
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    select.select_option("cedar")
    expect(picker.locator("option")).to_have_count(3)
    expect(picker).to_have_value("4")
    data["pool"] = idle
    refresh()
    # A network change drops the prior address, ticket, worker, duration and all confirmations.
    select.select_option("cedar")
    panel.locator("#pool-minutes").select_option("60")
    panel.locator("#pool-threads").select_option("2")
    address.fill(ADDRESS)
    submit.click()
    expect(destination).to_have_text(ADDRESS)
    for i in range(3):
        checks.nth(i).check()
    expect(start).to_be_enabled()
    coin.select_option("SOL")
    expect(start).to_be_hidden()
    expect(select).to_have_value("")
    expect(panel.locator("#pool-threads")).to_have_value("4")
    expect(panel.locator("#pool-minutes")).to_have_value("15")
    no_destination()
    expect(panel).to_contain_text("SOL on Solana → Continue → Copy")
    expect(panel).to_contain_text("0.05 SOL")
    expect(panel).to_contain_text("balances are separate")
    expect(panel.get_by_role("link", name="SOL payout rules")).to_have_attribute(
        "href", "https://unmineable.com/coins/SOL"
    )
    select.select_option("cedar")
    for bad in (
        ADDRESS,
        SOL[:31],
        SOL + "f",
        "1" * 32,
        "1" * 44,
        SOL[:31] + "l",
        "O" * 33,
        SOL + " ",
    ):
        address.fill(bad)
        expect(submit).to_be_disabled()
    address.fill("1" * 31 + "2")
    expect(submit).to_be_enabled()
    address.fill(SOL)
    submit.click()
    expect(destination).to_have_text(SOL)
    expect(start).to_be_disabled()
    assert calls[-1] == dict(
        action="review", device="cedar", coin="SOL", address=SOL, threads=4, minutes=15
    )
    for i in range(3):
        expect(checks.nth(i)).not_to_be_checked()
        checks.nth(i).check()
    expect(start).to_be_enabled()
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    coin.select_option("POL")
    no_destination()
    expect(start).to_be_hidden()
    expect(panel).to_contain_text("3 POL")
    expect(panel).not_to_contain_text("0.05 SOL")
    data["pool"] = dict(running, coin="SOL", tag="Ai9Y…Ai9Y", detail="Never echo " + SOL)
    refresh()
    expect(stop).to_be_enabled()
    expect(panel.locator(".pool-session")).to_contain_text("SOL on Solana · Ai9Y…Ai9Y")
    no_destination()
    data["pool"] = idle
    refresh()
    expect(setup).to_be_visible()
    assert sum(body["action"] == "start" for body in calls) == 1
    if extended:
        setup.click()
        select.select_option("cedar")
        review["ticket"] = "invalid"
        address.fill(ADDRESS)
        submit.click()
        expect(panel).to_contain_text("Local review failed")
        expect(start).to_be_hidden()
        no_destination()
        review["ticket"] = TICKET
        panel.locator("#pool-threads").select_option("6")
        panel.locator("#pool-minutes").select_option("360")
        address.fill(ADDRESS)
        submit.click()
        expect(destination).to_have_text(ADDRESS)
        assert calls[-1]["threads"] == 6 and calls[-1]["minutes"] == 360
        panel.locator("#pool-cancel").click()
        no_destination()
        # A short authorization, a paused host and a changed worker must each fail closed.
        data["pool"] = dict(idle, eligible=[dict(pc, expires=now + 360 * 60 + 29)])
        refresh()
        address.fill(ADDRESS)
        expect(submit).to_be_disabled()
        data["pool"] = idle
        refresh()
        submit.click()
        expect(destination).to_have_text(ADDRESS)
        data["stopped"] = True
        refresh()
        expect(setup).to_be_hidden()
        no_destination()
        data["stopped"] = False
        refresh()
        setup.click()
        address.fill(ADDRESS)
        submit.click()
        expect(destination).to_have_text(ADDRESS)
        data["pool"] = dict(idle, eligible=[dict(pc, id="other")])
        refresh()
        expect(start).to_be_hidden()
        expect(select).to_have_value("")
        no_destination()
        data["pool"] = idle
        refresh()
        setup.click()
        select.select_option("cedar")
        review["expires"] = int(time.time()) + 2
        address.fill(ADDRESS)
        submit.click()
        expect(destination).to_have_text(ADDRESS)
        expect(panel).to_contain_text("Review expired", timeout=3500)
        no_destination()
        review["expires"] = now + 600
        page.evaluate("window.hold=true")
        address.fill(ADDRESS)
        submit.click()
        page.wait_for_function("typeof window.release==='function'")
        page.evaluate(
            "computeView.activate(false);window.hold=false;window.release();delete window.release"
        )
        no_destination()
        page.evaluate("computeView.activate(true)")
        setup.click()
        address.fill(ADDRESS)
        submit.click()
        expect(destination).to_have_text(ADDRESS)
        for i in range(3):
            checks.nth(i).check()
        page.evaluate("window.fail=true")
        start.click()
        expect(start).to_be_hidden()
        expect(panel).not_to_contain_text("Synthetic failure")
        no_destination()
        refresh()
        assert sum(body["action"] == "start" for body in calls) == 2
        data["pool"] = running
        refresh()
        expect(stop).to_be_enabled()
        data["pool"] = dict(running, state="stopping")
        refresh()
        expect(stop).to_be_disabled()
        data.pop("pool")
        refresh()
        expect(panel).to_be_hidden()
        no_destination()
    # A GPU is a separate opt-in. It cannot silently follow a worker or network change.
    page.evaluate("window.fail=false")
    dedicated.update(gpu=True, gpu_ready=False, gpu_detail="Cool the card <svg> before retrying.")
    trial_pc = dict(pc, gpu=True, gpu_ready=True)
    trial_idle = dict(idle, eligible=[trial_pc, dedicated])
    data["pool"] = trial_idle
    refresh()
    expect(setup).to_be_visible()
    if not panel.locator("details").evaluate("el=>el.open"):
        setup.click()
    coin.select_option("SOL")
    select.select_option("miner")
    expect(gpu).to_be_hidden()
    coin.select_option("POL")
    select.select_option("cedar")
    expect(gpu).to_be_hidden()
    select.select_option("miner")
    expect(gpu).to_be_visible()
    expect(gpu).to_be_disabled()
    expect(gpu).not_to_be_checked()
    expect(panel.locator("#pool-gpu-hint")).to_have_text(dedicated["gpu_detail"])
    expect(panel.locator("svg")).to_have_count(0)
    address.fill(ADDRESS)
    submit.click()
    expect(destination).to_have_text(ADDRESS)
    assert "gpu" not in calls[-1]
    expect(panel.locator("#pool-gpu-terms")).to_be_hidden()
    panel.locator("#pool-cancel").click()
    dedicated.update(gpu_ready=True, gpu_detail="")
    refresh()
    expect(gpu).to_be_enabled()
    expect(gpu).not_to_be_checked()
    expect(gpu).to_have_accessible_name("Add GTX 1060 · WildRig NG 30%")
    gpu.check()
    expect(projection).to_contain_text("CPU only · At 4,000 H/s")
    refresh()
    expect(gpu).to_be_checked()
    duration = panel.locator("#pool-minutes")
    for value in ("60", "360"):
        duration.select_option(value)
        expect(gpu).to_be_hidden()
        expect(gpu).not_to_be_checked()
        duration.select_option("15")
        expect(gpu).not_to_be_checked()
        gpu.check()
    select.select_option("cedar")
    expect(gpu).to_be_hidden()
    select.select_option("miner")
    expect(gpu).not_to_be_checked()
    gpu.check()
    coin.select_option("SOL")
    select.select_option("miner")
    expect(gpu).to_be_hidden()
    expect(gpu).not_to_be_checked()
    coin.select_option("POL")
    select.select_option("miner")
    if extended:
        # Late responses must not restore a ticket after the worker loses permission.
        gpu.check()
        address.fill(ADDRESS)
        page.evaluate("window.hold=true")
        submit.click()
        page.wait_for_function("typeof window.release==='function'")
        dedicated.update(gpu=False)
        refresh()
        expect(gpu).to_be_hidden()
        page.evaluate("window.hold=false;window.release();delete window.release")
        expect(start).to_be_hidden()
        no_destination()
        dedicated.update(gpu=True)
        refresh()
        expect(gpu).to_be_enabled()
    gpu.check()
    address.fill(ADDRESS)
    submit.click()
    expect(destination).to_have_text(ADDRESS)
    assert calls[-1] == dict(
        action="review",
        device="miner",
        address=ADDRESS,
        threads=8,
        minutes=15,
        coin="POL",
        gpu=True,
    )
    disclosure = panel.locator("#pool-gpu-terms")
    expect(disclosure).to_be_visible()
    expect(panel.locator(".pool-confirm strong")).to_contain_text(
        "CPU + GPU trial · 8 CPU threads + GTX 1060 · WildRig NG 30%"
    )
    expect(disclosure).not_to_contain_text("if WildRig requests another connection")
    for phrase in (
        "quantus.unmineable.com",
        "on first use",
        "without external CA confirmation",
        "public address only to the pool",
        "contacts its publisher over HTTPS",
        "signed developer fee",
        "observed 0% for version 1.0.14",
        "stops the GPU if the fee is nonzero or unavailable",
        "75 °C",
        "CPU continues",
        "CPU only",
    ):
        expect(disclosure).to_contain_text(phrase)
    expect(checks).to_have_count(3)
    expect(checks.nth(2)).to_have_accessible_name(
        "I allow the worker to share my public address and its IP with unMineable over pinned TLS "
        "and allow the separate XMRig developer connection. "
        "I authorize the 15-minute CPU + GPU trial, including quantus.unmineable.com and the "
        "separate WildRig publisher fee check."
    )
    expect(start).to_be_disabled()
    for i in range(3):
        checks.nth(i).check()
    expect(start).to_be_enabled()
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    dedicated.update(gpu_ready=False, gpu_detail="Too hot.")
    refresh()
    expect(start).to_be_hidden()
    expect(gpu).not_to_be_checked()
    expect(gpu).to_be_disabled()
    expect(panel).to_contain_text("GPU trial is no longer available")
    no_destination()
    dedicated.update(gpu_ready=True)
    refresh()
    expect(gpu).not_to_be_checked()
    gpu.check()
    address.fill(ADDRESS)
    submit.click()
    expect(destination).to_have_text(ADDRESS)
    for i in range(3):
        expect(checks.nth(i)).not_to_be_checked()
        checks.nth(i).check()
    mixed = dict(
        running,
        device="miner",
        threads=8,
        gpu_state="running",
        gpu_temp_c=68.5,
        gpu_hashes_per_second=42_350_000,
        gpu_accepted=3,
        gpu_rejected=0,
        gpu_detail="Synthetic <svg> GPU " + ADDRESS,
    )
    data["pool"] = mixed
    page.evaluate("d=>{window.fixture=d}", data)
    start.click()
    status = panel.locator("#pool-gpu-status")
    expect(status).to_be_visible()
    assert calls[-1] == dict(action="start", ticket=TICKET, confirmed=True)
    expect(status).to_contain_text("Running")
    expect(status).to_contain_text("Synthetic <svg> GPU [hidden]")
    expect(status.locator("svg")).to_have_count(0)
    expect(status.locator("dd")).to_have_text(["68.5 °C", "42.35 MH/s", "3", "0"])
    expect(panel).to_contain_text("They do not confirm a payout")
    expect(panel).to_contain_text("2,480.5 H/s")
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    no_destination()
    for mode in ("checking", "starting", "completed", "failed", "stopped"):
        data["pool"] = dict(mixed, gpu_state=mode, gpu_hashes_per_second=None, gpu_temp_c=None)
        refresh()
        expect(status).to_contain_text(mode.title())
        expect(status.locator("dd")).to_have_text(["—", "—", "3", "0"])
        expect(panel).to_contain_text("2,480.5 H/s")
        expect(stop).to_be_enabled()
    page.evaluate("d=>{window.fixture=d}", dict(data, pool=trial_idle))
    stop.click()
    expect(stop).to_be_hidden()
    expect(status).to_have_count(0)
    assert calls[-1] == {"action": "stop"}
    setup.click()
    select.select_option("miner")
    expect(gpu).not_to_be_checked()
    no_destination()
    # Only explicit clicks fetch generic calculator rates. All arithmetic uses
    # session measurements regardless of any benchmarks in the same snapshot.
    estimate = panel.get_by_role("button", name="Estimate POL earnings")
    result = panel.locator("#pool-rates-result")
    expect(estimate).to_be_hidden()
    assert page.evaluate("window.rateRequests") == []
    rates = dict(at=now, randomx=0.3, quantus=0.012)
    page.evaluate("r=>{window.rates=r}", rates)
    data["pool"] = dict(running, hashes_per_second=2000)
    refresh()
    expect(estimate).to_be_visible()
    expect(panel.locator("#pool-rates-info")).to_contain_text(
        "unMineable’s public calculator with generic speeds. No wallet address is sent."
    )
    expect(result).to_be_hidden()
    assert page.evaluate("window.rateRequests") == []
    estimate.click()
    expect(result).to_contain_text("Estimate at last speed · CPU only · 0.6 POL/day")
    expect(result).to_contain_text("CA$0.00225/hour")
    expect(result).to_contain_text(
        "120 active hours from zero to 3 POL, before fees, costs and downtime"
    )
    expect(stop).to_be_enabled()
    data["market"]["at"] = now - 3601
    refresh()
    expect(result).not_to_contain_text("CA$")
    expect(result).to_contain_text("0.6 POL/day")
    data["market"]["at"] = now
    combined = dict(mixed, gpu=True, hashes_per_second=2000, gpu_hashes_per_second=50_000_000)
    data["pool"] = combined
    refresh()
    expect(result).to_be_hidden()
    assert page.evaluate("window.rateRequests") == [{"action": "pool-rates"}]
    estimate.click()
    expect(result).to_contain_text("CPU + GPU · 1.2 POL/day · CA$0.00450/hour")
    expect(result).to_contain_text("60 active hours")
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    for update in (
        dict(gpu_state="failed"),
        dict(gpu_state="stopped"),
        dict(gpu_state="starting"),
        dict(gpu_hashes_per_second=None),
        dict(gpu_hashes_per_second=0),
    ):
        data["pool"] = dict(combined, **update)
        refresh()
        expect(result).to_contain_text("CPU only · 0.6 POL/day")
    data["pool"] = dict(combined, hashes_per_second=4000)
    refresh()
    expect(result).to_contain_text("CPU + GPU · 1.8 POL/day")
    assert len(page.evaluate("window.rateRequests")) == 2
    for change in (
        dict(coin="SOL"),
        dict(state="stopped"),
        dict(state="starting"),
        dict(state="failed"),
        dict(hashes_per_second=None),
        dict(hashes_per_second="2000"),
        dict(hashes_per_second=0),
    ):
        data["pool"] = dict(combined, **change)
        refresh()
        expect(estimate).to_be_hidden()
        expect(result).to_have_text("")
    data["pool"] = dict(combined, state="completed", gpu_state="completed")
    refresh()
    expect(estimate).to_be_enabled()
    expect(result).to_be_hidden()
    estimate.click()
    expect(result).to_contain_text("CPU + GPU · 1.2 POL/day")
    assert page.evaluate("window.rateRequests") == [{"action": "pool-rates"}] * 3
    no_destination()
    if extended:
        for bad in (dict(at=now - 3601), dict(randomx="0.3"), dict(quantus=-1)):
            page.evaluate("r=>{window.rates=r}", dict(rates, **bad))
            estimate.click()
            expect(result).to_contain_text("Rates unavailable")
            expect(result).not_to_contain_text("POL/day")
        page.evaluate("window.failRates=true")
        estimate.click()
        expect(result).to_contain_text("Rates unavailable")
        expect(result).not_to_contain_text("Untrusted error text")
        refresh()
        assert page.evaluate("window.rateRequests") == [{"action": "pool-rates"}] * 7
        page.evaluate("r=>{window.rates=r;window.holdRates=true;window.failRates=false}", rates)
        data["pool"] = combined
        refresh()
        estimate.click()
        expect(estimate).to_be_disabled()
        expect(stop).to_be_enabled()
        data["pool"] = running
        refresh()
        expect(estimate).to_be_enabled()
        page.evaluate("window.releaseRates()")
        expect(result).to_be_hidden()
        assert page.evaluate("window.rateRequests") == [{"action": "pool-rates"}] * 8
    assert not errors, errors


def main():
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        for width, height in ((1366, 880), (390, 844), (320, 680)):
            with browser.new_context(
                viewport={"width": width, "height": height}, locale="en-US", reduced_motion="reduce"
            ) as context:
                exercise(context.new_page(), width == 1366)
    print(
        "Verified POL and SOL sessions, GPU opt-in, status, expiry, stop and mobile layouts offline."
    )


if __name__ == "__main__":
    main()
