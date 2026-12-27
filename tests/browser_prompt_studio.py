"""Exercise the real JARVIS page with synthetic writers and an inert review popup.

Every browser request is intercepted, including the popup's first navigation.
Only the disposable fixture's random loopback port receives HTTP requests.
"""

import base64
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import test_release
from playwright.sync_api import expect, sync_playwright

from jarvis.prompt_studio import FRAME_MODELS, compose

JARVIS = "http://127.0.0.1:8765"
FRAME = "http://127.0.0.1:8177"
PREVIEW = FRAME + "/jarvis-draft"
IDEA = "A paper fox in snow. <img src=x onerror=alert(1)>"
ANSWER = "One slow shot of a folding paper fox. <img src=x>"
PEER = dict(
    id="worker",
    label="Studio PC",
    model="Demo",
    online=True,
    enabled=True,
    busy=False,
    revision="rev7",
)


def bridge(page, send, status, expected):
    page.evaluate("""() => {
        const open=window.open.bind(window);
        window.open=(...args)=>window.studioWindow=open(...args);
    }""")
    with page.expect_popup() as opened:
        send.click()
    popup = opened.value
    try:
        popup.wait_for_url(PREVIEW)
        assert popup.url == PREVIEW
        expect(send).to_be_disabled()
        popup.evaluate("""() => {
          window.received=[];
          window.addEventListener('message', e=>received.push({origin:e.origin,data:e.data}));
          window.tell=type=>opener.postMessage({type:'frame-studio:'+type,version:1},'http://127.0.0.1:8765');
        }""")
        page.evaluate("""() => {
          const origin="http://127.0.0.1:8177", source=window.studioWindow;
          const data={type:'frame-studio:ready',version:1};
          for(const fields of [
            {source:window},{origin:'http://127.0.0.1:8178'},
            {data:{...data,version:2}},{data:{...data,extra:true}},
            {data:{...data,type:'frame-studio:received'}}
          ]) window.dispatchEvent(new MessageEvent('message',{source,origin,data,...fields}));
          source.postMessage('barrier', origin);
        }""")
        popup.wait_for_function("received.length > 0")
        assert popup.evaluate("received.map(e=>e.data)") == ["barrier"]
        popup.evaluate("tell('ready'); tell('ready'); tell('received')")
        expect(status).to_contain_text("Draft received")
        expect(send).to_be_enabled()
        popup.evaluate("tell('ready')")
        page.evaluate("window.studioWindow.postMessage('done','http://127.0.0.1:8177')")
        popup.wait_for_function("received.at(-1).data === 'done'")
        assert popup.evaluate("received.slice(1,-1)") == [dict(origin=JARVIS, data=expected)]
    finally:
        popup.close()


def check(context, f, narrow):
    page = context.new_page()
    errors, calls, previews, jobs, cancelled = [], [], [], [], []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.set_default_timeout(5000)
    studio = f.app.prompt_studio
    devices = dict(
        devices=[
            dict(PEER, power="managed"),
            dict(PEER, id="offline", online=False, enabled=False, power="managed"),
            dict(PEER, id="busy", busy=True),
            dict(PEER, id="old", revision=None),
        ],
        paused=False,
    )
    studio.devices = lambda: devices
    result = dict(
        status="done", prompt=ANSWER, negative="noise", seconds=1.5, tokens_per_second=21.47
    )

    def start(body, chat):
        assert not chat
        jobs.append(body)
        return {"id": str(len(jobs))}

    def poll(key, cancel):
        assert key == str(len(jobs))
        if cancel:
            cancelled.append(key)
            return {"status": "cancelled"}
        return result.copy()

    studio.start = start
    studio.status = poll

    def intercept(route):
        req = route.request
        if req.method == "GET" and req.url == PREVIEW:
            assert not req.headers.get("authorization") and not req.headers.get("referer")
            previews.append(req.url)
            route.fulfill(
                body="<!doctype html><title>Test preview</title>", content_type="text/html"
            )
            return
        if not req.url.startswith(JARVIS + "/"):
            errors.append(req.url)
            route.abort()
            return
        path = req.url[len(JARVIS) :]
        if req.method != "GET":
            assert path.startswith("/api/prompt-studio/") and req.method == "POST", path
            calls.append((path.rsplit("/", 1)[-1], req.post_data_json))
        headers = {k: v for k, v in req.headers.items() if k in ("authorization", "content-type")}
        if req.method == "POST":
            headers["origin"] = f.server.origin
        response = context.request.fetch(
            f.server.origin + path,
            method=req.method,
            data=req.post_data,
            headers=headers,
            max_redirects=0,
            max_retries=3 if req.method == "GET" else 0,
        )
        route.fulfill(response=response)
        response.dispose()

    context.route("**/*", intercept)
    page.add_init_script("""
      Object.defineProperty(navigator, 'clipboard', {value:{
        async writeText(text){window.virtualClipboard=text;},
        async readText(){return window.virtualClipboard;}
      }});
    """)
    page.goto(JARVIS + "/#token=" + f.app.token)

    def control(key):
        return page.locator("#prompt-studio-" + key)

    def open_editor():
        if narrow:
            page.locator("#menu").click()
        if not control("open").is_visible():
            page.locator("#workspace-more").click()
        control("open").click()
        expect(control("dialog")).to_be_visible()

    expect(page.locator("#shell")).to_be_visible()
    assert not errors, errors
    open_editor()
    assert not calls and not previews
    model, idea, writer, output, negative, send, status = map(
        control, ("model", "idea", "writer", "prompt", "negative", "send", "status")
    )
    expect(control("quick")).to_be_disabled()
    expect(control("start")).to_be_disabled()
    expect(send).to_be_disabled()
    expect(writer).to_have_value("local")
    expect(idea).to_have_attribute("maxlength", "1200")
    for field in (output, negative):
        expect(field).to_have_attribute("maxlength", "2000")

    defaults = {"image": "anima", "photo": "klein", "video": "wan22", "remix": "wan22"}
    for mode, choices in FRAME_MODELS.items():
        control("mode-" + mode).click()
        expect(model).to_have_value(defaults[mode])
        expect(output).to_have_accessible_name(
            "Edited prompt (optional)" if mode == "image" else "Prompt"
        )
        assert model.evaluate("el=>[...el.options].map(o=>o.value)") == list(choices)
        control("example").click()
        assert idea.input_value()
        idea.fill(IDEA)
        for choice in (*choices[1:], choices[0]):
            model.select_option(choice)
            if choice == "illustration":
                expect(control("model-hint")).to_contain_text("Runs locally")
                expect(control("negative")).to_be_visible()
                expect(model.locator("option:checked")).to_contain_text("Animagine XL 4.0 Opt")
            elif choice == "qwen21":
                expect(control("model-hint")).to_contain_text("Research or evaluation only")
                expect(model.locator("option:checked")).to_contain_text("evaluation")
            elif choice == "wan14fast":
                expect(control("model-hint")).to_contain_text("4 fixed steps")
                if mode == "remix":
                    expect(control("model-hint")).to_contain_text("1–4 active steps")
            elif choice == "wan14":
                expect(control("model-hint")).to_contain_text("20 steps, CFG 3.5")
            elif choice == "zimage" and mode == "photo":
                expect(control("model-hint")).to_contain_text("Strength")
            with page.expect_response("**/prompt-studio/quick"):
                control("quick").click()
            draft = compose(mode, choice, IDEA)
            expect(control("quick")).to_be_enabled()
            expect(output).to_have_value(draft["prompt"])
            expect(negative).to_have_value(draft["negative"])
            expect(control("guide")).to_have_text(draft["guide"])
            assert negative.is_visible() == bool(draft["negative"])
            assert calls[-1] == ("quick", dict(mode=mode, model=choice, idea=IDEA))
            assert control("dialog").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    assert len(calls) == sum(map(len, FRAME_MODELS.values())) and not previews and not jobs
    control("mode-image").click()
    expect(output).to_have_value(compose("image", "anima", IDEA)["prompt"])
    model.select_option("lightning")
    expect(negative).to_be_hidden()
    expect(negative).to_have_value("")
    control("mode-video").click()
    model.select_option("wan21")
    control("start").click()
    expect(status).to_contain_text("1.5 s")
    expect(status).to_contain_text("21.5 tokens/s")
    expect(output).to_have_value(ANSWER)
    request = dict(mode="video", model="wan21", idea=IDEA)
    assert jobs == [dict(request, device="local", revision="")]
    output.fill("An edited shot")
    negative.fill("flicker")
    control("copy").click()
    expect(status).to_contain_text("Copied")
    assert page.evaluate("navigator.clipboard.readText()") == "An edited shot"
    control("copy-negative").click()
    expect(status).to_contain_text("Copied")
    assert page.evaluate("navigator.clipboard.readText()") == "flicker"
    control("devices").click()
    expect(writer.locator("option")).to_have_count(5)
    expect(writer.locator("option:disabled")).to_have_count(3)
    expect(page.locator("#ps-power-worker")).to_have_text("Unload AI")
    expect(page.locator("#ps-power-offline")).to_have_text("Load AI")
    expect(writer).to_have_value("local")
    writer.select_option("worker")
    expect(control("privacy")).to_contain_text("Studio PC")
    control("roles").click()
    roles = page.locator("#pc-roles")
    expect(roles).to_be_visible()
    expect(roles.locator("#pc-role-add")).to_be_enabled()
    roles.get_by_role("button", name="Refresh", exact=True).click()
    expect(roles.locator("#pc-role-add")).to_be_enabled()
    roles.get_by_role("button", name="Done").click()
    expect(status).to_contain_text("Still using Studio PC")
    expect(writer).to_have_value("worker")
    expect(output).to_have_value("An edited shot")
    expect(negative).to_have_value("flicker")
    assert len(jobs) == 1 and not previews
    result.update(status="running")
    with page.expect_response("**/prompt-studio/status"):
        control("start").click()
    expect(send).to_be_disabled()
    expect(idea).to_be_disabled()
    assert jobs[-1] == dict(request, device=PEER["id"], revision=PEER["revision"])
    with page.expect_response("**/prompt-studio/cancel"):
        control("cancel").click()
    assert cancelled == ["2"]
    expect(output).to_have_value("An edited shot")
    result.update(status="error", message="Synthetic error")
    control("start").click()
    expect(status).to_contain_text("Synthetic error")
    expect(output).to_have_value("An edited shot")
    devices.update(paused=True, devices=[])
    control("devices").click()
    expect(status).to_contain_text("Remote AI is paused")
    expect(page.locator("#ps-power-worker")).to_have_count(0)
    expect(writer).to_have_value("local")
    expect(writer.locator("option")).to_have_count(1)
    bridge(
        page,
        send,
        status,
        dict(
            type="jarvis:draft",
            version=1,
            mode="video",
            model="wan21",
            prompt="An edited shot",
            negative="flicker",
        ),
    )
    assert previews == [PREVIEW]
    for kind, selected in (
        ("photo", "qwen21"),
        ("image", "zimage"),
        ("video", "wan14"),
        ("remix", "wan14fast"),
    ):
        control("mode-" + kind).click()
        model.select_option(selected)
        with page.expect_response("**/prompt-studio/quick"):
            control("quick").click()
        expect(send).to_be_enabled()
        expected = compose(kind, selected, IDEA)
        payload = dict(
            type="jarvis:draft", version=1, mode=kind, model=selected, prompt=expected["prompt"]
        )
        if expected["negative"]:
            payload.update(negative=expected["negative"])
        bridge(page, send, status, payload)
    assert previews == [PREVIEW] * 5
    control("mode-photo").click()
    model.select_option("klein")
    expect(negative).to_be_hidden()
    if not narrow:
        bridge(
            page,
            send,
            status,
            dict(
                type="jarvis:draft",
                version=1,
                mode="photo",
                model="klein",
                prompt=compose("photo", "klein", IDEA)["prompt"],
            ),
        )
    page.evaluate("""() => {
      const timer=window.setTimeout;
      window.setTimeout=(fn,ms,...args)=>{
        if(ms!==15000)return timer(fn,ms,...args);
        window.expireHandoff=fn;
        return timer(fn,ms,...args);
      };
    }""")
    with page.expect_popup() as opened:
        send.click()
    popup = opened.value
    popup.wait_for_url(PREVIEW)
    page.evaluate("window.expireHandoff()")
    expect(status).to_contain_text("did not confirm")
    expect(send).to_be_enabled()
    popup.evaluate("""() => {
      window.replies=[];
      window.addEventListener('message',e=>replies.push(e.data));
      opener.postMessage({type:'frame-studio:ready',version:1},'http://127.0.0.1:8765');
    }""")
    page.evaluate("window.studioWindow.postMessage('barrier','http://127.0.0.1:8177')")
    popup.wait_for_function("replies.at(-1)==='barrier'")
    assert popup.evaluate("replies") == ["barrier"]
    popup.close()
    page.evaluate("window.open=()=>null")
    send.click()
    expect(status).to_contain_text("Allow pop-ups")
    assert not page.locator("#prompt-studio-dialog img").count()
    assert IDEA not in page.evaluate("JSON.stringify([localStorage,sessionStorage])")
    result.update(status="running")
    with page.expect_response("**/prompt-studio/status"):
        control("start").click()
    with page.expect_response("**/prompt-studio/cancel"):
        page.keyboard.press("Escape")
    assert cancelled == ["2", "4"]
    expect(control("dialog")).to_be_hidden()
    open_editor()
    expect(idea).to_have_value("")
    expect(output).to_have_value("")
    expect(writer).to_have_value("local")
    # Text-to-image uses only the owner API, with no network access or writer.
    batch = dict(status="running", message="Drawing", total=2, completed=0, progress=0.25)
    requests = []
    pixel = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )

    def image_start(body):
        requests.append(body)
        studio.renderer.key = str(len(requests))
        return {"id": studio.renderer.key}

    def image_status(key, cancel=False):
        assert key == str(len(requests))
        if cancel:
            batch.update(status="cancelled", message="Stopped")
        return batch.copy()

    studio.renderer.start = image_start
    studio.renderer.status = image_status
    studio.renderer.image = lambda key, index: pixel
    expect(control("render")).to_be_disabled()
    before_renders = len(calls)
    idea.fill(IDEA)
    model.select_option("lightning")
    control("amount").select_option("2")
    control("size").select_option("768x1152")
    control("render").click()
    expect(status).to_contain_text("Drawing")
    assert requests == [
        dict(model="lightning", prompt=IDEA, negative="", width=768, height=1152, count=2)
    ]
    expect(control("progress")).to_have_attribute("value", "0.25")
    expect(control("render-stop")).to_be_enabled()
    control("close").click()
    expect(control("dialog")).to_be_hidden()
    batch.update(status="done", message="Saved", completed=2, progress=1)
    open_editor()
    expect(status).to_contain_text("Saved")
    expect(control("picture").locator("img")).to_have_count(1)
    expect(control("save")).to_have_attribute("download", "Jarvis-image-1.png")
    control("next").click()
    expect(control("number")).to_contain_text("2 of 2")
    expect(control("save")).to_have_attribute("download", "Jarvis-image-2.png")
    assert control("save").get_attribute("href").startswith("data:image/png;base64,")
    assert control("dialog").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    control("prev").click()
    expect(control("save")).to_have_attribute("download", "Jarvis-image-1.png")
    control("clear").click()
    expect(control("gallery")).to_be_hidden()
    # An explicit recovery survives losing all browser-side render state.
    with page.expect_response("**/prompt-studio/render-current"):
        control("recover").click()
    expect(control("picture").locator("img")).to_have_count(1)
    expect(idea).to_have_value("")
    assert len(requests) == 1
    control("clear").click()
    idea.fill(IDEA)
    output.fill("A red kite")
    expect(control("source")).to_have_value("prompt")
    batch.update(status="queued", message="Waiting for the chat model", completed=0, progress=None)
    control("render").click()
    expect(status).to_contain_text("Waiting for the chat model")
    expect(control("render-stop")).to_be_enabled()
    assert requests[-1]["prompt"] == "A red kite"
    with page.expect_response("**/prompt-studio/render-cancel"):
        control("render-stop").click()
    expect(status).to_contain_text("Stopped")
    assert all(name.startswith("render") for name, _ in calls[before_renders:])
    assert IDEA not in page.evaluate("JSON.stringify([localStorage,sessionStorage])")
    control("clear").click()
    control("mode-video").click()
    expect(output).to_have_value("")
    control("example").click()
    control("clear").click()
    expect(idea).to_have_value("")
    control("close").click()
    expect(control("dialog")).to_be_hidden()
    before = len(calls)
    page.keyboard.press("Control+k")
    search = page.locator("#quick-dialog input")
    search.fill("Frame Studio")
    search.press("Enter")
    expect(control("dialog")).to_be_visible()
    control("close").click()
    expect(control("dialog")).to_be_hidden()
    if narrow:
        page.locator("#menu").click()
    if not page.locator("#go-tools").is_visible():
        page.locator("#workspace-more").click()
    page.locator("#go-tools").click()
    control("tools").click()
    expect(control("dialog")).to_be_visible()
    assert len(calls) == before
    assert not f.provider.received and not errors, errors


def main():
    browsers = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": browsers}),
        patch("jarvis.prompt_studio.prepare_editor", return_value={"ready": True}),
        patch("jarvis.agent_nodes.exchange", side_effect=AssertionError("unexpected worker I/O")),
        sync_playwright() as p,
    ):
        browser = p.chromium.launch()
        for width, height in [(1366, 860), (320, 640)]:
            f = test_release.WebTests()
            f.setUp()
            context = browser.new_context(
                viewport=dict(width=width, height=height),
                service_workers="block",
            )
            try:
                check(context, f, width < 600)
            finally:
                context.close()
                f.tearDown()
                f.doCleanups()
        browser.close()
    print(
        "Prompt Studio desktop and mobile drafts, workers, cancellation and local review bridge passed."
    )


if __name__ == "__main__":
    main()
