"""Exercise Instagram sender review and Qwen 4 export in a disposable local browser."""

import json
import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from jarvis import qwen4, qwen4_compare, qwen4_trial
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.web import LocalServer, WebApp

OWNER = "Fixture Owner"
STATION = "inbox/river-station"
UNAVAILABLE = "inbox/unavailable-east"
DIRECT = [
    ("Which train should we take?", "Take the early train."),
    ("Where should we meet?", "Meet me by the clock."),
]
SCOPED = ("Can we walk there?", "We can take the trail.")
OTHER = ("Are the boats ready?", "They are still moored.")
SAMPLE = [
    ("What should I bring?", "Bring a blue umbrella."),
    ("Where are the maps?", "Look in the front pocket."),
]


def add_thread(app, thread, peer, exchanges, *, group=False):
    turns = []
    if group:
        turns.append(("Third speaker", "Is everyone coming today?"))
    for prompt, answer in exchanges:
        turns.extend([(peer, prompt), (OWNER, answer)])
    content = {
        "thread_path": thread,
        "participants": [{"name": name} for name in sorted({name for name, _ in turns})],
        "messages": [
            {"sender_name": name, "timestamp_ms": 1700000000000 + i * 1000, "content": text}
            for i, (name, text) in enumerate(turns)
        ],
    }
    path = app.agent.settings.inbox / ("instagram-" + thread.split("/")[-1] + ".json")
    path.write_text(json.dumps(content), encoding="utf-8")
    app.imports.import_path(path)


def verify_export(root):
    [directory] = (root / "learning-datasets").glob("qwen4-*")
    manifest = json.loads((directory / "manifest.json").read_text())
    checkpoint = qwen4.CHECKPOINTS[qwen4.ABLITERATED_MODEL]
    assert manifest["model"] == qwen4.ABLITERATED_MODEL
    assert manifest["quant_source"] == checkpoint.source
    assert manifest["quant_revision"] == checkpoint.revision
    splits, pairs = [], []
    for filename in ("train.jsonl", "validation.jsonl"):
        groups = {row["group"] for row in manifest["examples"][filename]}
        assert groups
        splits.append(groups)
        for line in (directory / filename).read_text().splitlines():
            prompt, answer = json.loads(line)["messages"]
            assert (prompt["role"], answer["role"]) == ("user", "assistant")
            pairs.append((prompt["content"], answer["content"]))
    assert splits[0].isdisjoint(splits[1])
    assert sorted(pairs) == sorted([*DIRECT, SCOPED, *SAMPLE])


def exercise(page, app, server):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def local_only(route):
        if route.request.url.startswith(server.origin + "/"):
            route.continue_()
        else:
            errors.append("Unexpected non-local browser request")
            route.abort()

    page.route("**/*", local_only)
    page.goto(server.origin + "/#token=" + app.token)
    page.locator('#workspace-nav [data-view="memory"]').click()
    page.get_by_role("tab", name="Accounts", exact=True).click()
    page.locator("#owner-aliases").fill(OWNER)
    page.get_by_role("button", name="Save my names", exact=True).click()
    expect(page.locator("#continuity-notice")).to_contain_text("Your names are saved")

    coverage = page.get_by_role("region", name="Sender coverage")
    learning = page.locator("#learning-view")
    form = learning.locator("form").filter(has_text="Find writing-style examples")
    choices = form.get_by_role("checkbox", name="Include this reply")

    def review(group, thread, pairs):
        library = page.locator('#workspace-nav [data-view="library"]')
        if not library.is_visible():
            page.locator("#menu").click()
        library.click()
        page.get_by_role("tab", name="Instagram people", exact=True).click()
        coverage.get_by_role("button", name="Check sender coverage").click()
        expect(coverage.get_by_text("Direct conversations (3)", exact=True)).to_be_visible()
        expect(coverage.get_by_text("Unavailable accounts (2)", exact=True)).to_be_visible()
        coverage.get_by_text(group, exact=True).click()
        card = coverage.get_by_role("article").filter(has_text=thread)
        expect(card).to_be_visible()
        assert card.evaluate("el => el.scrollWidth <= el.clientWidth")
        card.get_by_role("button", name="Review replies", exact=True).click()
        expect(learning).to_be_visible()
        expect(form.get_by_label("Platform", exact=True)).to_have_value("instagram")
        expect(form.get_by_label("Conversation ID (optional)")).to_have_value(thread)
        expect(choices).to_have_count(len(pairs))
        expect(form.locator("pre")).to_have_count(2 * len(pairs))
        for prompt, answer in pairs:
            expect(form.get_by_text(prompt, exact=True)).to_be_visible()
            expect(form.get_by_text(answer, exact=True)).to_be_visible()
        expect(form.get_by_text(OTHER[1], exact=True)).to_have_count(0)

    def approve(number):
        button = form.get_by_role("button", name=f"Approve selected replies ({number})")
        expect(button).to_be_enabled()
        button.click()
        expect(choices).to_have_count(0)
        expect(learning.get_by_role("status")).to_contain_text(f"Approved {number} ")

    review("Direct conversations (3)", STATION, DIRECT)
    expect(form.get_by_role("button", name="Approve selected replies (0)")).to_be_disabled()
    choices.nth(0).check()
    choices.nth(1).check()
    assert not app.learning.backend.preview()["pairs"]
    approve(2)
    expect(form.get_by_text("approved", exact=True)).to_have_count(2)

    page.set_viewport_size({"width": 390, "height": 844})
    review("Unavailable accounts (2)", UNAVAILABLE, [SCOPED])
    choices.first.check()
    approve(1)
    learning.get_by_text("Review training dataset", exact=True).click()
    model = learning.get_by_label("Training model", exact=True)
    expect(model.locator(f'option[value="{qwen4.ABLITERATED_MODEL}"]')).to_contain_text("SC117")
    model.select_option(qwen4.ABLITERATED_MODEL)
    expect(learning.get_by_text("3 examples ready", exact=False)).to_be_visible()
    expect(learning.get_by_role("button", name="Train Qwen 4")).to_be_disabled()

    form.get_by_role("button", name="Preview Instagram replies", exact=True).click()
    expect(form.get_by_label("Conversation ID (optional)")).to_have_value("")
    expect(form.get_by_text("2 pending replies from 2 conversations.")).to_be_visible()
    expect(choices).to_have_count(2)
    for prompt, answer in SAMPLE:
        expect(form.get_by_text(prompt, exact=True)).to_be_visible()
        expect(form.get_by_text(answer, exact=True)).to_be_visible()
    assert form.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    form.get_by_role("button", name="Select all displayed pending replies").click()
    approve(2)
    expect(learning.get_by_text("5 examples ready", exact=False)).to_be_visible()
    expect(model).to_have_value(qwen4.ABLITERATED_MODEL)
    learning.get_by_role("button", name="Save Qwen 4 dataset locally").click()
    expect(learning.get_by_text("Dataset saved to ", exact=False)).to_be_visible()
    verify_export(app.agent.settings.home)
    # Use a fake lab and a real authenticated job to test the trial controls.
    trained = {}

    def run(learner, model, mode, digest, **kwargs):
        assert mode == "reviewed" and model == qwen4.ABLITERATED_MODEL
        trained.update(
            directory="/fixture/isolated",
            steps=4,
            skipped=0,
            held_out=1,
            before=3.1,
            after=2.9,
            seconds=2,
            digest=digest,
        )
        return dict(trained)

    with (
        patch.object(qwen4_trial, "installed", return_value=True),
        patch.object(qwen4_trial, "latest", side_effect=lambda *a, **k: dict(trained) or None),
        patch.object(qwen4_trial, "run", side_effect=run) as training,
        patch.object(
            qwen4_compare,
            "compare_reviewed",
            return_value={
                "base": {"answer": "Base fixture answer"},
                "adapter": {"answer": "Trial fixture answer"},
            },
        ) as compared,
    ):
        page.once("dialog", lambda dialog: dialog.accept())
        button = learning.get_by_role("button", name="Run local Qwen 4 trial")
        expect(button).to_be_enabled(timeout=8000)
        button.click()
        prompt = learning.get_by_label("Try your Qwen 4 adapter")
        expect(prompt).to_be_visible(timeout=10000)
        prompt.fill("A synthetic comparison question")
        learning.get_by_role("button", name="Compare Qwen 4 answers").click()
        expect(learning.get_by_text("Trial fixture answer", exact=True)).to_be_visible(
            timeout=10000
        )
        expect(learning.get_by_text("Base fixture answer", exact=True)).to_be_visible()
        training.assert_called_once()
        compared.assert_called_once()
        assert compared.call_args.args[2] == trained["digest"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        settings = Settings(
            root,
            root / "work",
            root / "db",
            "http://127.0.0.1:1",
            "fixture",
            "fixture-embed",
            4,
            20,
            import_watch=False,
        )
        with patch.dict(
            os.environ,
            {
                "JARVIS_QWEN4_HOME": str(root / "qwen"),
                "JARVIS_MODEL_LAB_HOME": str(root / "lab"),
            },
        ):
            app = WebApp(JarvisAgent.create(settings))
            add_thread(app, STATION, "Casey", DIRECT)
            add_thread(app, UNAVAILABLE, "Instagram User", [SCOPED])
            add_thread(app, "inbox/unavailable-west", "Instagram User", [OTHER])
            add_thread(app, "inbox/blue", "Rae", SAMPLE[:1])
            add_thread(app, "inbox/green", "Jordan", SAMPLE[1:])
            add_thread(
                app, "inbox/group", "Pat", [("Where is everyone?", "We are here.")], group=True
            )
            server = LocalServer(("127.0.0.1", 0), app)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(app.learning.backend, "_run") as worker, sync_playwright() as p:
                    browser = p.chromium.launch()
                    try:
                        page = browser.new_page(viewport={"width": 1400, "height": 900})
                        page.set_default_timeout(6000)
                        exercise(page, app, server)
                        worker.assert_not_called()
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(2)
    print(
        "Verified Instagram coverage, scoped reviews, batch approval, SC117 export and mobile layout."
    )


if __name__ == "__main__":
    main()
