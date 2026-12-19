"""Synthetic laptop controls. No worker, hub, provider, miner or account access."""

import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "src/jarvis/static"
ADDRESS = "0x" + "ab" * 20
TICKET = "cd" * 32
BOOT = """
const $=id=>document.getElementById(id),state={token:'synthetic'};
function node(tag,text,cls){
  const element=document.createElement(tag);
  if(text!==undefined)element.textContent=text;
  if(cls)element.className=cls;
  return element;
}
function uiIcon(){return node('span')}
Storage.prototype.setItem=()=>{throw new Error('Unexpected storage write')};
window.calls=[];window.rateRequests=[];
async function api(path,body){
  if(path==='compute'&&!body)return fixture;
  if(path==='compute/market'){
    rateRequests.push(structuredClone(body));
    if(window.failRates)throw new Error('Private rate error');
    if(window.holdRates)return new Promise(resolve=>{window.releaseRates=()=>resolve(window.rates)});
    return window.rates;
  }
  calls.push({path,...structuredClone(body)});
  if(window.fail)throw new Error('Private error');
  if(body.action==='host-review'){
    const reply=window.ticket;
    if(window.hold)return new Promise(resolve=>{window.release=()=>resolve(reply)});
    return reply;
  }
  if(body.action==='stop'){
    fixture.stopped=true;fixture.spare=stopping;
    return fixture;
  }
  fixture.spare=body.action==='host-test'?testing:body.action==='host-start'?running:stopped;
  return body.action==='host-start'?fixture.spare:fixture;
}
"""


def exercise(page, extended):
    errors = []
    page.route("**/*", lambda route: route.abort())
    page.on("request", lambda req: errors.append("Unexpected network request"))
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("console", lambda msg: errors.append("Unexpected console output"))
    page.set_default_timeout(3000)
    now = int(time.time())
    sample = dict(threads=1, hashes_per_second=515.3, peak_cpu_c=69, at=now)
    bumped = dict(sample, threads=2, hashes_per_second=661.1)
    idle = dict(
        enabled=True,
        state="idle",
        available=True,
        kind=None,
        samples=[],
        detail="Ready on AC",
    )
    measured = dict(idle, samples=[sample])
    testing = dict(
        idle,
        kind="test",
        threads=1,
        state="testing",
        seconds_left=84,
        available=False,
        detail="Test in progress",
    )
    running = dict(
        measured,
        state="running",
        kind="pool",
        detail="Running",
        threads=1,
        hashes_per_second=520,
        seconds_left=825,
        accepted=8,
        rejected=1,
        peak_cpu_c=68.5,
        available=False,
    )
    stopped = dict(running, state="stopped", seconds_left=0, detail="Stopped", available=True)
    stopping = dict(running, state="stopping", detail="Waiting to stop")
    ticket = dict(ticket=TICKET, expires=now + 120)
    data = dict(
        devices=[dict(id="local", kind="host", state="online")],
        stopped=False,
        trial=dict(state="idle", eligible=[], history=[]),
        jobs=[],
        pool=dict(state="running", coin="POL", eligible=[], device="other", detail="Still running"),
    )

    html = (STATIC / "index.html").read_text()
    assert html.index("/compute_spare.js") < html.index("/compute.js")
    section = html[html.index('<section id="compute-view"') : html.index('<section id="home-view"')]
    page.set_content(
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<div id="shell">' + section.replace(" hidden>", ">", 1) + "</div>"
    )
    page.add_style_tag(path=STATIC / "style.css")
    page.add_script_tag(content=BOOT)
    for script in ("compute_pool.js", "compute_spare.js", "compute.js"):
        page.add_script_tag(path=STATIC / script)
    page.evaluate(
        "f=>{Object.assign(window,f);computeView.activate(true)}",
        dict(
            fixture=data,
            rates=dict(at=now, randomx=1, quantus=0.02),
            testing=testing,
            running=running,
            stopping=stopping,
            stopped=stopped,
            ticket=ticket,
        ),
    )
    panel = page.locator("#compute-spare")
    setup = panel.locator("summary")
    read = page.locator("#spare-address")
    selector = page.locator("#spare-threads")
    test = page.locator("#spare-test")
    estimate = page.locator("#spare-estimate")
    result = page.locator("#spare-estimate-result")
    review = page.locator("#spare-review")
    destination = page.locator("#spare-destination")
    start = page.locator("#spare-start")
    stop = page.locator("#spare-stop")
    badge = page.locator("#spare-state")

    def refresh(status, block=False):
        page.evaluate(
            "d=>{window.fixture=d;computeView.refresh()}",
            dict(data, spare=status, stopped=block),
        )

    def no_private_data():
        assert page.evaluate(
            """values=>values.every(value=>!document.body.textContent.includes(value)
            &&![...document.querySelectorAll('input')].some(i=>i.value.includes(value))
            &&!location.href.includes(value)&&!JSON.stringify(history.state).includes(value))""",
            [ADDRESS, TICKET],
        )

    def width_check():
        assert panel.evaluate("(el)=>el.scrollWidth<=el.clientWidth+1")

    def submit_review():
        read.fill(ADDRESS)
        review.click()
        expect(destination).to_have_text(ADDRESS)
        expect(read).to_have_value("")
        expect(start).to_be_disabled()
        expect(panel.locator("input:checked")).to_have_count(0)
        expect(panel).to_contain_text("self-signed")
        expect(panel).to_contain_text("1–10%")
        expect(panel).to_contain_text("Polygon PoS")
        expect(panel).to_contain_text("15 minutes")
        width_check()

    expect(panel).to_be_hidden()
    refresh(dict(idle, enabled=False, detail="Not installed"))
    expect(panel).to_contain_text("Not installed")
    expect(panel).to_contain_text("COMPUTE.md")
    width_check()
    expect(setup).to_be_hidden()
    refresh(idle)
    expect(setup).to_be_visible()
    expect(selector).to_be_hidden()
    setup.click()
    expect(selector).to_have_value("1")
    expect(panel).to_contain_text("115 seconds")
    expect(panel).to_contain_text("desktop session")
    expect(selector.locator("option")).to_have_count(2)
    expect(test).to_be_enabled()
    expect(read).to_be_hidden()
    width_check()
    expect(estimate).to_be_hidden()
    assert page.evaluate("calls.length + rateRequests.length") == 0
    test.click()
    expect(badge).to_have_text("Testing")
    expect(panel).to_contain_text("1m 24s")
    expect(setup).to_be_hidden()
    expect(stop).to_be_enabled()
    stop.click()
    expect(badge).to_have_text("Stopped")
    assert page.evaluate("calls") == [
        dict(path="compute", action="host-test", threads=1),
        dict(path="compute", action="host-stop"),
    ]
    data["market"] = dict(at=now, payouts={"POL": 0.1})
    refresh(measured)
    setup.click()
    expect(panel).to_contain_text("515.3 H/s")
    read.fill(ADDRESS)
    expect(estimate).to_be_enabled()
    assert page.evaluate("rateRequests") == []
    estimate.click()
    expect(result).to_contain_text("0.5153 POL/day")
    expect(result).to_contain_text("CA$0.0515/day")
    expect(result).to_contain_text("before fees, costs and downtime")
    assert page.evaluate("rateRequests") == [dict(action="pool-rates")]
    width_check()
    data["market"]["at"] = now - 3601
    refresh(measured)
    expect(result).to_contain_text("0.5153 POL/day")
    expect(result).not_to_contain_text("CA$")
    if extended:
        page.evaluate("window.failRates=true")
        estimate.click()
        expect(result).to_contain_text("unavailable")
        expect(panel).not_to_contain_text("Private rate error")
        page.evaluate("window.failRates=false; window.rates.at-=3601")
        estimate.click()
        expect(result).to_contain_text("expired")
        page.evaluate("window.rates.at+=3601")
    page.evaluate("window.holdRates=true")
    estimate.click()
    expect(estimate).to_be_disabled()
    expect(review).to_be_enabled()
    expect(read).to_have_value(ADDRESS)
    selector.select_option("2")
    expect(estimate).to_be_hidden()
    selector.select_option("1")
    page.evaluate("releaseRates();window.holdRates=false")
    expect(result).to_be_hidden()
    expect(estimate).to_be_enabled()
    selector.select_option("2")
    no_private_data()
    expect(read).to_be_hidden()
    refresh(dict(idle, samples=[sample, dict(bumped, at=now - 86460)]))
    expect(read).to_be_hidden()
    expect(estimate).to_be_hidden()
    refresh(dict(idle, samples=[sample, bumped]))
    expect(panel).to_contain_text("661.1 H/s")
    selector.select_option("1")
    read.fill(ADDRESS + "ab" * 12)
    expect(read).to_have_value("")
    expect(review).to_be_disabled()
    submit_review()
    expect(panel).to_contain_text("XMRig")
    expect(panel).to_contain_text("rx.unmineable.com")
    expect(panel).not_to_contain_text("quantus.unmineable.com")
    page.locator("#spare-cancel").click()
    no_private_data()
    submit_review()
    refresh(dict(measured, available=False, detail="Laptop is too warm"))
    expect(test).to_be_disabled()
    expect(panel).to_contain_text("too warm")
    expect(panel).to_contain_text("Power Saver")
    no_private_data()
    refresh(measured)
    submit_review()
    refresh(dict(idle, samples=[dict(sample, at=now - 20)]))
    no_private_data()
    refresh(measured)
    submit_review()
    for key in ("match", "eligible"):
        page.locator("#spare-" + key).check()
        expect(start).to_be_disabled()
    page.locator("#spare-consent").check()
    expect(start).to_be_enabled()
    start.click()
    expect(badge).to_have_text("Mining")
    no_private_data()
    expect(setup).to_be_hidden()
    expect(stop).to_be_enabled()
    expect(panel).to_contain_text("13m 45s")
    expect(panel).to_contain_text("8 / 1")
    expect(panel).to_contain_text("68.5 °C")
    expect(panel).to_contain_text("520 H/s")
    expect(page.locator("#pool-stop")).to_be_visible()
    width_check()
    assert page.evaluate("calls.slice(-2)") == [
        dict(path="compute/pool", action="host-review", threads=1, address=ADDRESS),
        dict(path="compute/pool", action="host-start", ticket=TICKET, confirmed=True),
    ]
    page.locator("#compute-stop").click()
    expect(badge).to_have_text("Stopping")
    expect(stop).to_be_disabled()
    refresh(stopped, True)
    expect(setup).to_be_hidden()
    no_private_data()
    assert page.evaluate('calls.filter(c=>c.action==="host-start").length') == 1
    if extended:
        refresh(measured)
        setup.click()
        submit_review()
        setup.click()
        expect(destination).to_have_text("")
        no_private_data()
        setup.click()
        read.fill(ADDRESS)
        page.evaluate("window.hold=true")
        review.click()
        expect(review).to_be_disabled()
        refresh(measured, True)
        page.evaluate("release();window.hold=false")
        no_private_data()
        refresh(measured)
        setup.click()
        page.evaluate("window.fail=true")
        read.fill(ADDRESS)
        review.click()
        expect(panel).to_contain_text("Review failed")
        expect(panel).not_to_contain_text("Private error")
        no_private_data()
        page.evaluate("window.fail=false;window.ticket.expires=Math.floor(Date.now()/1000)+2")
        submit_review()
        expect(panel).to_contain_text("Review expired")
        no_private_data()
        read.fill(ADDRESS)
        page.evaluate("computeView.activate(false)")
        no_private_data()
        page.evaluate("computeView.activate(true)")
        refresh(running)
        page.evaluate("computeSpare.clear()")
        expect(stop).to_be_enabled()
        expect(badge).to_have_text("Unconfirmed")
        stop.click()
        expect(badge).to_have_text("Stopped")
        expect(page.locator("#pool-stop")).to_be_visible()
        no_private_data()
        assert page.evaluate('calls.filter(c=>c.action==="host-start").length') == 1
    gpu_test = dict(testing, threads="gpu", gpu_enabled=True, gpu_ready=False)
    gpu_session = dict(
        running,
        threads="gpu",
        gpu_enabled=True,
        gpu_ready=False,
        gpu_temp_c=54,
        hashes_per_second=23.4e6,
    )
    page.evaluate(
        "f=>{Object.assign(window,f)}", dict(testing=gpu_test, running=gpu_session, ticket=ticket)
    )
    gpu = dict(measured, gpu_enabled=True, gpu_ready=True)
    refresh(gpu)
    setup.click()
    expect(selector.locator("option")).to_have_count(3)
    selector.select_option("gpu")
    expect(panel).to_contain_text("RTX 4050 · 20% compute")
    expect(panel).to_contain_text("either laptop CPU or GPU")
    expect(read).to_be_hidden()
    expect(test).to_be_enabled()
    test.click()
    expect(badge).to_have_text("Testing")
    assert page.evaluate("calls.at(-1)") == dict(path="compute", action="host-test", threads="gpu")
    gpu.update(samples=[sample, dict(sample, threads="gpu", hashes_per_second=22.3e6)])
    refresh(gpu)
    setup.click()
    expect(selector).to_have_value("gpu")
    expect(panel).to_contain_text("22.3 MH/s")
    estimate.click()
    expect(result).to_contain_text("0.446 POL/day")
    expect(result).not_to_contain_text("CA$")
    width_check()
    submit_review()
    expect(result).to_be_hidden()
    refresh(dict(gpu, gpu_ready=False, gpu_detail="GPU too warm"))
    no_private_data()
    expect(test).to_be_disabled()
    expect(panel).to_contain_text("GPU too warm")
    expect(panel).to_contain_text("Power Saver")
    selector.select_option("1")
    expect(test).to_be_enabled()
    expect(panel).not_to_contain_text("GPU too warm")
    selector.select_option("gpu")
    refresh(gpu)
    submit_review()
    refresh(measured)
    expect(selector.locator("option")).to_have_count(2)
    no_private_data()
    refresh(gpu)
    selector.select_option("gpu")
    submit_review()
    expect(panel).to_contain_text("quantus.unmineable.com")
    expect(panel).to_contain_text("WildRig NG")
    expect(panel).to_contain_text("nonzero or unavailable")
    expect(panel).to_contain_text("75 °C")
    expect(panel).not_to_contain_text("XMRig")
    for key in ("match", "eligible", "consent"):
        page.locator("#spare-" + key).check()
    expect(start).to_be_enabled()
    start.click()
    expect(badge).to_have_text("Mining")
    no_private_data()
    expect(panel).to_contain_text("23.4 MH/s")
    expect(panel).to_contain_text("54 °C")
    expect(stop).to_be_enabled()
    assert page.evaluate("calls.slice(-2)") == [
        dict(path="compute/pool", action="host-review", threads="gpu", address=ADDRESS),
        dict(path="compute/pool", action="host-start", ticket=TICKET, confirmed=True),
    ]
    width_check()
    stop.click()
    expect(badge).to_have_text("Stopped")
    no_private_data()
    assert page.evaluate("rateRequests") == [dict(action="pool-rates")] * (5 if extended else 3)
    assert not errors, errors


def main():
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        for width, height in ((1366, 880), (390, 844), (320, 680)):
            with browser.new_context(
                viewport={"width": width, "height": height},
                locale="en-US",
                reduced_motion="reduce",
            ) as context:
                exercise(context.new_page(), width == 1366)
    print(
        "Verified spare CPU/GPU tests, manual POL estimates, review, thermal, privacy and stop controls offline."
    )


if __name__ == "__main__":
    main()
