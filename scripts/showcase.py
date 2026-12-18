"""Record a guided JARVIS walkthrough using a temporary, fictional library.

Install the project, Playwright and its Chromium runtime in a development
environment. Run python scripts/showcase.py --output /path/to/new-folder.
The session, library, agent roster and secrets are disposable. No live models,
accounts, microphone or other JARVIS installation are required.
"""

import argparse
import json
import os
import re
import shutil
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright
from showcase_architecture import render_architecture

VIEWPORT = {"width": 1536, "height": 1080}
QUOTE = "I prefer Neovim for Python. I can edit the trail map without leaving the terminal."
SCENES = [
    (
        "home",
        "Home",
        "Start with your own files. This library contains a fictional hiking project.",
    ),
    ("library", "Library", "Search an imported conversation and check who wrote the message."),
    ("memory", "Memory", "Read the original quote before saving a preference."),
    (
        "chat",
        "New chat",
        "In a new chat, JARVIS can recall the approved fact without loading a model.",
    ),
    (
        "agents",
        "Agents",
        "Check the recipient before sending a separate task. This example stays unsent.",
    ),
]

# Only the recording page gets this frame. The application files never change.
FRAME = """
body { background: radial-gradient(ellipse at 95% 35%,#202456,transparent 56%),
                   radial-gradient(ellipse at 0% 80%,#113842,transparent 50%),#0b1224;
       overflow:clip; }
#shell { position:absolute; inset:60px 34px 100px; height:auto; overflow:clip;
         border-radius:16px; border:1px solid #3b4965; box-shadow:0 20px 55px #03061270; }
#demo-top, #demo-bottom { position:fixed; left:40px; right:40px; display:flex;
  align-items:center; justify-content:space-between; color:#f0f6ff; font-family:var(--font); }
#demo-top { top:0; height:60px; font-size:13px; letter-spacing:2px; font-weight:700; }
#demo-top > span { color:#80e2cf; letter-spacing:1.6px; font-size:12px; }
#demo-bottom { bottom:0; height:100px; gap:28px; justify-content:flex-start;
               font-weight:550; font-size:22px; letter-spacing:-.28px; }
#demo-bottom strong { display:flex; gap:15px; align-items:center; color:#a0c4ff;
    font-size:18px; border-right:1px solid #3d4a64; padding-right:26px; }
#demo-bottom b { font-size:21px; color:#80e2cf; font-variant-numeric:tabular-nums; }
#demo-steps { margin-left:auto; display:flex; align-items:center; gap:5px; }
#demo-steps i { height:5px; width:29px; border-radius:4px; background:#364260; }
#demo-steps .done { background:#80e2cf; }
#demo-arrow { position:fixed; top:0; left:0; pointer-events:none; z-index:200;
              filter:drop-shadow(0 1px 3px #000b); }
#demo-arrow[hidden] {display:none;}
#tour-cover { position:fixed; inset:0; z-index:300; pointer-events:none; display:grid;
  place-content:center; justify-items:center; text-align:center; letter-spacing:-1.6px;
  background:radial-gradient(ellipse at 50% 90%,#234c68,transparent 54%),
             radial-gradient(ellipse at 65% 10%,#252b67,transparent 64%),#070f21;
  color:white; font:700 65px/1.25 var(--font); transition:opacity .35s ease; }
#tour-cover span {font-size:17px;letter-spacing:3px;color:#74e1ca;margin-bottom:30px;}
#tour-cover small {font-size:25px; color:#bbcae6; letter-spacing:0; font-weight:500;
  margin:27px 0 110px;}
#tour-cover .ui-icon {width:115px; height:115px; padding:18px; color:white;
  border-radius:32px; margin-bottom:55px; background:linear-gradient(135deg,#689dff,#4b42f9);}
#tour-cover p { position:absolute; bottom:60px; width:100%; letter-spacing:2px;
  font:700 14px/1.6 var(--font); color:#a3bedf; }
"""
SLATE = """
<header id="demo-top">JARVIS LOCAL &nbsp; / &nbsp; PRODUCT TOUR
  <span>FICTIONAL DATA &nbsp; · &nbsp; SIMULATED DEVICES</span></header>
<footer id="demo-bottom"><strong><b></b><span></span></strong><span></span>
  <div id="demo-steps"></div></footer>
<svg id="demo-arrow" width="25" height="32" viewBox="0 0 25 32" hidden>
  <path fill="white" stroke="#0b1428" stroke-width="1.65" stroke-linejoin="round"
    d="M1 1L3 26L9 20L14 30L19 27L14 17L23 17Z"/>
</svg>"""


COVER = """
<section id="tour-cover">
  <span>JARVIS LOCAL</span>
  <div>From a message to a memory</div>
  <small>Search an archive, confirm a fact and recall it in a new conversation.</small>
  <p>FICTIONAL DATA &nbsp; · &nbsp; SIMULATED DEVICES</p>
</section>"""


class Offline:
    """The model picker is populated, but no model is reachable."""

    def models(self):
        return ["qwen3.5:4b"]

    def embed(self, *_args, **_kwargs):
        raise AssertionError("No embedding calls in this demo")

    def chat_stream(self, *_args, **_kwargs):
        raise AssertionError("A reviewed fact should bypass inference")


def fixture(root):
    from jarvis.agent import JarvisAgent
    from jarvis.config import Settings
    from jarvis.database import Database
    from jarvis.projects import ProjectService
    from jarvis.retrieval import Retriever
    from jarvis.tools import ToolExecutor
    from jarvis.web import WebApp

    settings = Settings(
        root / "library",
        root / "workspace",
        root / "library" / "demo.sqlite3",
        "http://127.0.0.1:1",
        "qwen3.5:4b",
        "demo",
        4,
        20,
        import_inbox=root / "JarvisInbox",
        import_watch=False,
    )
    settings.initialize()
    db, provider = Database(settings.database), Offline()
    search = Retriever(db, provider, "demo")
    app = WebApp(
        JarvisAgent(settings, db, provider, search, ToolExecutor(settings.workspace, db, search))
    )
    source = settings.inbox / "instagram-weekend.zip"
    messages = [
        ("River", "How are you editing our Python map script?"),
        ("Juniper", QUOTE),
        ("River", "Great, I will add the ridge route after lunch."),
    ]
    thread = {
        "title": "Weekend trail map",
        "thread_path": "inbox/river_01",
        "participants": [{"name": "Juniper"}, {"name": "River"}],
        "messages": [
            {"sender_name": sender, "timestamp_ms": 1760180400000 + i * 60000, "content": content}
            for i, (sender, content) in reversed(list(enumerate(messages)))
        ],
    }
    with ZipFile(source, "x") as archive:
        archive.writestr("messages/inbox/river_01/message_1.json", json.dumps(thread))
    for name, content in [
        ("field-notes.md", "Carry enough water and check the ridge trail before setting out."),
        ("map-plan.md", "Export a printable map of the loop between the bridge and the ridge."),
        ("packing-list.txt", "Lunch, compass, water bottle, sketchbook and a small torch."),
    ]:
        (settings.inbox / name).write_text(content)
    batches = app.imports.scan()
    assert len(batches) == 4 and all(b["status"] == "complete" for b in batches)
    store = app.imports.store
    store.identify("instagram", "Juniper")
    (reply,) = store.records(query="Neovim")["records"]
    assert reply["author"] == "Juniper"
    store.propose("preferences.editor", "Neovim", reply["id"], QUOTE)
    assert len(store.proposals()) == 1
    for title in ("Weekend trail map", "Field journal"):
        ProjectService(db).create(title)
    for title in ("Print the map offline", "Check the ridge route", "Plan the next field trip"):
        db.create_conversation(title)
    for key, value in [("profile.name", "Juniper"), ("notes.format", "Markdown")]:
        db.upsert_memory(key, value, "demo")
    return app


@contextmanager
def demo_server(root):
    from jarvis.web import LocalServer

    app = fixture(root)
    with (
        patch.object(app.background, "start"),
        patch.object(app.learning, "start"),
        patch("jarvis.agent_nodes.exchange", side_effect=AssertionError("Worker I/O blocked")),
        LocalServer(("127.0.0.1", 0), app) as server,
    ):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(2)


DEVICES = [
    {
        "id": "local",
        "kind": "local",
        "label": "This laptop",
        "model": "Qwen 4",
        "capabilities": ["coding", "reasoning", "review"],
    },
    {
        "id": "studio",
        "kind": "ssh",
        "label": "Studio PC",
        "model": "Qwen3.5 9B",
        "capabilities": ["coding", "review"],
    },
    {
        "id": "iphone",
        "kind": "phone",
        "label": "iPhone",
        "model": "Qwen3.5 9B",
        "capabilities": ["summarize", "text"],
    },
]


def walk(page, server, output, video):
    errors = []
    app = server.app
    page.set_default_timeout(6000)
    page.on("pageerror", lambda _: errors.append("Javascript error"))

    def local(route):
        url = route.request.url
        if not url.startswith(server.origin + "/") or url.startswith(
            server.origin + "/api/agents/"
        ):
            errors.append("Unexpected external request or agent action")
            route.abort()
        elif url.endswith("/api/agents"):
            assert route.request.method == "GET"
            expiry = (datetime.now(timezone.utc) + timedelta(minutes=55)).isoformat()
            roster = [
                dict(
                    row,
                    online=True,
                    enabled=True,
                    busy=False,
                    expires_at=None if row["kind"] == "local" else expiry,
                )
                for row in DEVICES
            ]
            route.fulfill(json=dict(agents=roster, job=None))
        elif video and url == server.origin + "/":
            response = route.fetch()
            route.fulfill(
                response=response, body=response.text().replace("<body>", "<body>" + COVER)
            )
        elif url.endswith("/style.css"):
            response = route.fetch()
            route.fulfill(response=response, body=response.text() + FRAME)
        else:
            route.continue_()

    page.route("**/*", local)
    page.add_init_script("sessionStorage.setItem('jarvis-token', " + json.dumps(app.token) + ")")
    # Inspect visible text throughout the recording. The fixture has no
    # genuine credentials, but even its temporary token should never appear.
    page.add_init_script(r"""
       window.demoUnsafe = false;
       const check = () => {
         const text=document.body?.innerText || "";
         const key=sessionStorage.getItem("jarvis-token");
         if ((key && text.includes(key)) || /\/home\/|\/tmp\/|@|#token=|127\.0\.0\.1|[a-f0-9]{24}/i.test(text))
           window.demoUnsafe=true;
       };
       window.addEventListener('DOMContentLoaded',()=>{
          check();
          new MutationObserver(check).observe(document.body,
             {subtree:true,childList:true,characterData:true});
       });
    """)
    page.goto(server.origin + "/")
    expect(page.locator("#home-content")).to_contain_text("Field journal")
    page.evaluate(
        """([html,count])=>{
        document.body.insertAdjacentHTML('beforeend',html);
        document.querySelector('#demo-steps').innerHTML='<i></i>'.repeat(count);
    }""",
        [SLATE, len(SCENES)],
    )

    def wait(ms):
        if video:
            page.wait_for_timeout(ms)

    def scene(index):
        _, title, caption = SCENES[index]
        page.evaluate(
            """([num,title,caption])=>{
          document.querySelector('#demo-bottom b').textContent=String(num+1).padStart(2,'0');
          document.querySelector('#demo-bottom strong span').textContent=title;
          document.querySelector('#demo-bottom > span').textContent=caption;
          document.querySelectorAll('#demo-steps i').forEach((el,i)=>el.classList.toggle('done',i<=num));
        }""",
            [index, title, caption],
        )

    def click(el):
        if video:
            el.scroll_into_view_if_needed()
            el.evaluate("""el=>{
               const arrow=document.querySelector('#demo-arrow');
               const b=el.getBoundingClientRect();
               arrow.removeAttribute('hidden');
               arrow.style.transition='transform 300ms cubic-bezier(.4,0,.2,1)';
               arrow.style.transform='translate('+(b.x+b.width*.48)+'px,'+(b.y+b.height*.52)+'px)';
            }""")
            wait(420)
        el.click()
        if video:
            wait(180)
            page.locator("#demo-arrow").evaluate("a=>a.setAttribute('hidden','')")

    def write(selector, value):
        el = page.locator(selector)
        click(el)
        el.press_sequentially(value, delay=45 if video else 0)

    def shot(index):
        page.mouse.move(0, 0)
        page.evaluate("document.activeElement.blur()")
        page.wait_for_timeout(220)
        content = page.locator("body").inner_text()
        assert not errors and app.token not in content and app.agent_token not in content
        assert not re.search(r"/home/|/tmp/|@|#token=|127\.0\.0\.1|[a-f0-9]{24}", content)
        assert page.locator("#shell").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
        assert page.locator("#demo-top").bounding_box()["y"] == 0
        assert page.locator("#shell").evaluate("el=>el.scrollTop===0")
        assert page.locator("#demo-bottom").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
        page.screenshot(path=output / (SCENES[index][0] + ".png"))
        wait(3150)

    scene(0)
    if video:
        page.evaluate("""()=>{
          const cover=document.querySelector('#tour-cover');
          cover.prepend(uiIcon('logo'));
        }""")
        wait(2600)
        page.locator("#tour-cover").evaluate("e=>e.style.opacity='0'")
        wait(420)
        page.locator("#tour-cover").evaluate("e=>e.remove()")
    shot(0)
    scene(1)
    click(page.get_by_role("button", name="Search library", exact=True))
    write("#knowledge-query", "Neovim")
    click(page.locator("#continuity-search button.primary"))
    hits = page.locator("#knowledge-results")
    expect(hits).to_contain_text(QUOTE)
    expect(hits).to_contain_text("Juniper")
    hits.evaluate("""e=>{
      const viewport=document.querySelector('#workspace-view');
      const offset=e.getBoundingClientRect().top-viewport.getBoundingClientRect().top;
      viewport.scrollBy({top:offset-171,behavior:'smooth'});
    }""")
    page.wait_for_timeout(650)
    shot(1)
    scene(2)
    click(page.locator('#workspace-nav [data-view="memory"]'))
    click(page.locator("#memory-tab-review"))
    card = page.locator("[data-proposal-id]")
    expect(card).to_contain_text(QUOTE)
    save = card.get_by_role("button", name="Save memory", exact=True)
    expect(save).to_be_visible()
    shot(2)
    click(save)
    expect(card).to_have_count(0)
    wait(700)
    scene(3)
    click(page.locator("#new-chat"))
    write("#prompt", "Which editor do I prefer?")
    click(page.locator("#send"))
    expect(page.locator("#messages .assistant .message-body")).to_contain_text("Neovim")
    expect(page.locator("#route")).to_contain_text("Approved memory")
    expect(page.locator("#messages .answer-evidence-summary")).to_have_text(
        "1 saved source referenced."
    )
    shot(3)
    scene(4)
    click(page.locator('#workspace-nav [data-view="agents"]'))
    click(page.locator('.agent-picks [data-device="studio"]'))
    write("#agent-prompt", "Suggest two Neovim shortcuts for navigating Python files.")
    expect(page.locator("#agent-recipients")).to_have_text("Only Studio PC")
    expect(page.locator("#agent-stage")).to_be_empty()
    shot(4)
    assert page.evaluate("window.demoUnsafe===false"), "Review capture for unsafe text."
    assert not errors


def check_playback(browser, path):
    page = browser.new_page()
    try:
        page.goto(path.as_uri())
        page.wait_for_function(
            """()=>{
           const clip=document.querySelector("video");
           return clip && clip.readyState>=2 && Number.isFinite(clip.duration);
        }""",
            timeout=10000,
        )
        width, height, duration = page.locator("video").evaluate(
            "v=>[v.videoWidth,v.videoHeight,v.duration]"
        )
        assert width == VIEWPORT["width"] and height == VIEWPORT["height"] and duration >= 20
        print(f"Verified WebM playback at {width} x {height}, {duration:.1f} s.")
    finally:
        page.close()


def record(root, output, video):
    with demo_server(root) as server, sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            render_architecture(browser, output)
            params = (
                dict(record_video_dir=root / "capture", record_video_size=VIEWPORT) if video else {}
            )
            context = browser.new_context(
                viewport=VIEWPORT,
                reduced_motion="reduce",
                service_workers="block",
                timezone_id="UTC",
                **params,
            )
            page = context.new_page()
            walk(page, server, output, video)
            context.close()
            if video:
                page.video.save_as(output / "tour.webm")
                check_playback(browser, output / "tour.webm")
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--stills-only", action="store_true")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output folder.")
    with tempfile.TemporaryDirectory(prefix="demo-") as temp:
        root = Path(temp)
        target = root / "media"
        target.mkdir()
        home = root / "Juniper"
        home.mkdir()
        env = {
            "HOME": str(home),
            "PATH": os.defpath,
            "LANG": "C.UTF-8",
            "PLAYWRIGHT_BROWSERS_PATH": os.environ.get(
                "PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright")
            ),
        }
        with patch.dict(os.environ, env, clear=True):
            record(root, target, not args.stills_only)
        shutil.copytree(target, args.output)
    print("Verified fictional ZIP search, approval, chat readback and simulated device selection.")


if __name__ == "__main__":
    main()
