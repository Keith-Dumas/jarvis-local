"""Exercise GPU readiness in a synthetic, disconnected Compute workspace."""

from pathlib import Path

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "src/jarvis/static"
BOOT = """
const $=id=>document.getElementById(id),state={token:'mock'};
function node(tag,text,cls){
  const e=document.createElement(tag);
  if(text!==undefined)e.textContent=text;
  if(cls)e.className=cls;
  return e;
}
function uiIcon(){return node('span')}
window.writes=[];
async function api(path,body){
  if(path!=='compute'||body!==undefined){window.writes.push(path);throw new Error('Unexpected action')}
  if(window.fail)throw new Error('Disconnected');
  return window.fixture;
}
"""


def exercise(page):
    errors = []
    page.set_default_timeout(2500)
    page.route("**/*", lambda route: route.abort())
    page.on("request", lambda request: errors.append("Unexpected network request"))
    page.on("pageerror", lambda error: errors.append(str(error)))
    html = (STATIC / "index.html").read_text()
    assert html.count('src="/compute_gpu.js"') == 1
    assert html.count('id="compute-gpu"') == 1
    assert html.index("/compute_gpu.js") < html.index("/compute.js")
    assert html.index('id="compute-pool"') < html.index('id="compute-gpu"')
    section = html[html.index('<section id="compute-view"') : html.index('<section id="home-view"')]
    assert "<script" not in section
    page.set_content(
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<div id="shell">' + section.replace(" hidden>", ">", 1) + "</div>"
    )
    page.add_style_tag(path=STATIC / "style.css")
    page.add_script_tag(content=BOOT)
    for script in ("compute_pool.js", "compute_gpu.js", "compute.js"):
        page.add_script_tag(path=STATIC / script)
    base = dict(
        stopped=False,
        jobs=[],
        trial=dict(state="idle", eligible=[], history=[]),
        devices=[dict(id="studio", kind="pc", state="online", label="Studio PC")],
        pool=dict(state="running", device="studio", coin="POL", threads=4, minutes=15),
    )

    def refresh(items):
        page.evaluate("d=>{window.fixture=d;computeView.refresh()}", dict(base, gpu_prep=items))

    page.evaluate("d=>{window.fixture=d;computeView.activate(true)}", base)
    panel = page.locator("#compute-gpu")
    expect(panel).to_be_hidden()
    refresh([])
    expect(panel).to_be_hidden()
    refresh([None, {}, "invalid"])
    expect(panel).to_be_hidden()

    worker = dict(
        id="studio",
        label="Studio PC",
        gpu="Example desktop GPU",
        state="insufficient",
        detail="Other programs are using video memory.",
        free_mib=937,
        total_mib=6144,
        required_mib=3584,
        temperature=49.5,
        load=6,
        capability="6.1",
        profile="Etchash",
        exact=True,
    )
    missing = dict(
        worker,
        id="other",
        label="Bench PC",
        gpu=None,
        state="unknown",
        free_mib=None,
        total_mib=None,
        temperature=None,
        load=None,
        capability=None,
        detail="",
        exact=False,
    )
    refresh([worker, missing])
    expect(panel).to_be_visible()
    expect(panel.get_by_role("heading", name="GPU readiness")).to_be_visible()
    expect(panel).to_contain_text("Eligible PCs can add a 15-minute POL trial in Pool mining")
    expect(panel).not_to_contain_text("Paid mining uses the CPU only")
    expect(panel).to_contain_text("does not start a GPU miner")
    expect(page.locator("#compute-pool")).to_contain_text("Running")
    expect(panel.locator("button,input,select,a,form")).to_have_count(0)
    rows = panel.get_by_role("listitem")
    expect(rows).to_have_count(2)
    first, second = rows.nth(0), rows.nth(1)
    expect(first).to_contain_text("Studio PC")
    expect(first).to_contain_text("Example desktop GPU")
    expect(first).to_contain_text("Low VRAM")
    expect(first).to_contain_text("937 / 6,144 MiB")
    expect(first).to_contain_text("49.5 °C")
    expect(first).to_contain_text("6%")
    expect(first).to_contain_text(worker["detail"])
    expect(second).to_contain_text("GPU not reported")
    expect(second).to_contain_text("Missing readings")
    expect(second.locator(".gpu-line dd")).to_have_text(["—", "—", "—"])
    summary = first.locator("summary")
    summary.click()
    expect(first).to_contain_text("Driver-reported free")
    expect(first).to_contain_text("3,584 MiB")
    expect(first).to_contain_text("Short by 2,647 MiB")
    expect(first).to_contain_text("6.1")
    expect(first).to_contain_text("Etchash")
    summary.focus()
    refresh([dict(worker, exact=False, load=0), missing])
    expect(summary).to_be_focused()
    expect(first.locator("details dl")).to_be_visible()
    expect(first).to_contain_text("At most 937 MiB")
    expect(first).to_contain_text("Short by at least 2,647 MiB")
    expect(first).to_contain_text("Driver reservations")
    expect(first).to_contain_text("0%")
    expect(first).not_to_contain_text("Driver-reported free")
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    positive = dict(worker, free_mib=4912, load=0, state="available", detail="")
    refresh([positive])
    expect(rows).to_have_count(1)
    expect(first).to_contain_text("Hardware candidate")
    expect(first).to_contain_text("1,328 MiB above")
    expect(first).to_contain_text("A pool trial requires separate approval")
    expect(first).not_to_contain_text("Low VRAM")
    # Two profiles for the same physical worker have independent details and samples.
    sample = dict(at=1770000000, hashes_per_second=42_350_000, peak_gpu_c=51, elapsed_s=10)
    other = dict(positive, profile="Quantus", required_mib=768, sample=sample)
    refresh([worker, other])
    expect(rows).to_have_count(2)
    expect(first.locator(".gpu-profile")).to_have_text("Etchash")
    expect(second.locator(".gpu-profile")).to_have_text("Quantus")
    expect(first.locator("details dl")).to_be_visible()
    expect(second.locator("details dl")).to_be_hidden()
    expect(first.locator(".gpu-sample")).to_be_hidden()
    expect(second.locator(".gpu-sample")).to_contain_text(
        "Quantus 4.2.1 · Offline sample · 42.35 MH/s · peak 51 °C · 10 s"
    )
    expect(panel).not_to_contain_text("WildRig")
    expect(second.locator(".gpu-sample")).to_contain_text("2026")
    second.locator("summary").click()
    expect(second).to_contain_text("768 MiB")
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    wildrig = dict(sample, hashes_per_second=50_820_000, peak_gpu_c=74, at=1770000060)
    refresh([dict(worker, wildrig=wildrig), dict(other, wildrig=wildrig)])
    expect(first).not_to_contain_text("WildRig")
    alternate = second.locator(".gpu-wildrig")
    expect(alternate).to_be_visible()
    expect(alternate).to_contain_text(
        "WildRig NG 1.0.14 · 50% compute request · Offline sample · 50.82 MH/s · peak 74 °C · 10 s"
    )
    expect(alternate).to_contain_text("2026")
    expect(second).to_contain_text("20% higher than Quantus 4.2.1")
    expect(second).to_contain_text("Short offline tests only. No pool connection or payout.")
    expect(second).to_contain_text("75 °C stop limit")
    expect(second).not_to_contain_text("78 °C stop limit")
    expect(second.locator("details dl")).to_be_visible()
    expect(panel.locator("button,input,select,a,form")).to_have_count(0)
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    refresh([worker, dict(other, wildrig=dict(sample, hashes_per_second=33_880_000))])
    expect(second).to_contain_text("20% lower than Quantus 4.2.1")
    expect(second).not_to_contain_text("78 °C stop limit")
    refresh(
        [worker, dict(other, sample=None, wildrig=dict(wildrig, hashes_per_second=1_200_000_000))]
    )
    expect(alternate).to_be_visible()
    expect(alternate).to_contain_text("1,200 MH/s")
    expect(second).not_to_contain_text("Quantus 4.2.1")
    refresh([worker, dict(other, wildrig=dict(wildrig, at=None))])
    expect(alternate).to_be_hidden()
    expect(panel).not_to_contain_text("WildRig")
    expect(second).not_to_contain_text("78 °C stop limit")
    refresh([worker, dict(other, sample=dict(sample, peak_gpu_c=75, min_free_mib=710))])
    expect(second).to_contain_text("78 °C stop limit")
    expect(second).to_contain_text("lowest free VRAM 710 MiB")
    refresh([worker, dict(other, sample=dict(sample, hashes_per_second=-1))])
    expect(second).not_to_contain_text("78 °C stop limit")
    expect(second.locator(".gpu-sample")).to_be_hidden()
    expect(second).not_to_contain_text("Short offline tests")
    expect(panel).not_to_contain_text("42.35 MH/s")
    for state, message in (
        ("offline", "Offline"),
        ("paused", "Paused"),
        ("busy", "In use"),
        ("hot", "Too warm"),
        ("unsupported", "Unsupported"),
    ):
        refresh([dict(missing, state=state)])
        expect(panel).to_contain_text(message)
    dangerous = dict(
        worker,
        id="__proto__",
        label="<img onerror=bad>",
        gpu="<svg>" + ("x" * 90),
        profile="<script>bad()",
        detail="<iframe src=bad>",
        capability="<input>",
    )
    refresh([dangerous, dangerous])
    expect(rows).to_have_count(1)
    first.locator("summary").click()
    for key in ("label", "gpu", "profile", "detail", "capability"):
        expect(first).to_contain_text(dangerous[key])
    expect(panel.locator("script,svg,iframe,img,input")).to_have_count(0)
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    assert all(text not in panel.inner_text() for text in ("NaN", "undefined", "null"))
    page.evaluate("document.documentElement.dataset.theme='light'")
    refresh([positive])
    expect(first).to_contain_text("Hardware candidate")
    page.evaluate("window.fail=true;computeView.refresh()")
    expect(panel).to_be_hidden()
    expect(rows).to_have_count(0)
    page.evaluate("window.fail=false;computeView.refresh()")
    expect(panel).to_be_visible()
    page.evaluate("d=>{window.fixture=d;computeView.refresh()}", base)
    expect(panel).to_be_hidden()
    assert page.evaluate("window.writes") == []
    assert not errors, errors


def main():
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        for width, height in ((1366, 880), (768, 850), (390, 844), (320, 680)):
            with browser.new_context(
                viewport={"width": width, "height": height}, locale="en-US", reduced_motion="reduce"
            ) as context:
                exercise(context.new_page())
    print("Verified read-only GPU readiness, memory bounds and mobile layouts offline.")


if __name__ == "__main__":
    main()
