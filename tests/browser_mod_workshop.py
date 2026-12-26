"""Exercise the owner API in a throwaway workspace. Opt into real javac with JARVIS_TEST_LOCAL_COMPILER=1."""

import json
import os
import tempfile
import zipfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from test_mod_inspect import FABRIC, FORGE, JSON, PACK, TOML, archive
from test_release import WebTests

from jarvis import mod_compile

REAL_JAVA = os.environ.get("JARVIS_TEST_LOCAL_COMPILER") == "1"
COMPILE = mod_compile.compile_source
KIT_HOME = Path.home()


class CompilerPath(type(Path())):
    """Keep the web app in its temporary home. Only javac needs the installed toolchain."""

    @classmethod
    def home(cls):
        return KIT_HOME


API = "/api/desktop/mod-"
DRAFT = "My existing unsent message"
PROJECT = "Paper River"
KEY = "paper_river"
CHECKED = "example_1"
GAME = "1.20.1"


def compile_fixture(loader, minecraft, source, mod_id):
    assert loader in ("forge", "fabric") and minecraft == GAME
    assert "PrivateMod" in source
    key = f"local/{mod_id}/PrivateMod.class"
    if REAL_JAVA:
        with patch.object(mod_compile, "Path", CompilerPath):
            classes = COMPILE(loader, minecraft, source, mod_id)
        assert classes[key].startswith(bytes.fromhex("cafebabe0000003d"))  # release 17
        return classes
    return {key: b"fake"}


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    for selector in ("#desktop-hub:visible", "#build-shelf:visible"):
        for item in page.locator(selector).all():
            assert item.evaluate("el=>el.scrollWidth<=el.clientWidth+1"), selector


def inspect(page, filename, entries, expected=200):
    raw = archive(entries).getvalue()
    with page.expect_response("**" + API + "inspect") as sent:
        page.locator("#mod-archive").set_input_files(
            {"name": filename, "mimeType": "application/zip", "buffer": raw}
        )
    response = sent.value
    assert response.status == expected, response.text()
    assert response.request.headers["content-type"] == "application/octet-stream"
    assert response.request.post_data_buffer == raw
    return response.json()


def build(page, workspace, selector="#mod-build"):
    with page.expect_response("**" + API + "build") as sent:
        page.locator(selector).click()
    response = sent.value
    assert response.status == 200, response.text()
    result = response.json()
    expect(page.locator("#mod-result")).to_contain_text(result["folder"])
    for field in ("jar", "entry", "pack"):
        if relative := result[field]:
            path = (workspace / relative).resolve()
            assert path.is_relative_to(workspace) and path.is_file()
    fits(page)
    return result


def check_recipe(path, count):
    with zipfile.ZipFile(path) as jar:
        compiled = jar.read(f"local/{KEY}/PrivateMod.class")
        if REAL_JAVA:
            assert compiled.startswith(bytes.fromhex("cafebabe0000003d"))
        else:
            assert compiled == b"fake"
        rows = [
            json.loads(jar.read(name))
            for name in jar.namelist()
            if name.startswith(f"data/{KEY}/recipes/")
        ]
        assert any(
            row["ingredients"] == [{"item": "minecraft:sand"}]
            and row["result"] == {"item": "minecraft:glass", "count": count}
            for row in rows
        ), rows


def exercise(page, f, compiler, reveal):
    failures, requests, script_loads = [], [], []
    origin = f.server.origin
    panel = page.locator("#desktop-hub")
    prompt = page.locator("#prompt")

    def network(route):
        req = route.request
        path = urlsplit(req.url).path
        if not req.url.startswith(origin + "/"):
            failures.append("External request")
            return route.abort()
        if path == "/mod_workshop.js":
            script_loads.append(path)
        if path.startswith("/api/desktop/"):
            if (
                req.url != origin + path
                or req.method != "POST"
                or path
                not in {
                    "/api/desktop/kits",
                    API + "profiles",
                    API + "inspect",
                    API + "build",
                    API + "read",
                }
                or req.headers.get("authorization") != "Bearer " + f.app.token
            ):
                failures.append("Unexpected desktop request " + path)
                return route.abort()
            requests.append(path)
        elif path == "/api/builds/reveal":
            if req.method != "POST" or req.headers.get("authorization") != "Bearer " + f.app.token:
                failures.append("Unverified reveal")
                return route.abort()
            requests.append(path)
        elif path == "/api/builds":
            requests.append(path)
        elif req.method != "GET":
            failures.append("Unexpected action " + path)
            return route.abort()
        route.continue_()

    page.set_default_timeout(20000 if REAL_JAVA else 6500)
    page.route("**/*", network)
    page.on("pageerror", lambda err: failures.append(str(err)))
    # Stub the clipboard and desktop portal. No real path leaves the test process.
    page.add_init_script("""
        Object.defineProperty(navigator, 'clipboard', {value:{
          writeText: async path => {
            if(window.failCopy)throw new Error('blocked');
            window.copied=path;
          }
        }});
    """)
    page.goto(origin + "/#token=" + f.app.token)
    expect(page.locator("#home-mods")).to_be_visible()
    assert not requests and not failures and not compiler.called and not script_loads
    assert not list(f.workspace.iterdir())
    page.evaluate("selectWorkspace('chat')")
    prompt.fill(DRAFT)
    page.evaluate("selectWorkspace('home')")

    def open_workshop(direct=False):
        if not direct:
            page.locator("#home-kits").click()
            expect(page.locator("#hub-workshop")).to_be_visible()
        with page.expect_response("**" + API + "profiles") as profiles:
            page.locator("#home-mods" if direct else "#hub-workshop").click()
        assert profiles.value.ok
        expect(page.locator("#mod-profile")).to_be_visible()
        fits(page)

    open_workshop(direct=True)
    assert "/api/desktop/kits" not in requests
    expect(page.locator("#mod-quick")).to_be_in_viewport(ratio=1)
    expect(page.locator("#mod-profile")).to_have_value("forge:26.2")
    expect(page.locator("#mod-dependency")).to_be_hidden()
    expect(page.locator(".mod-addon summary")).to_be_visible()
    expect(page.locator("#mod-quick")).to_be_visible()
    expect(page.locator("#mod-build")).to_have_text("Build empty starter")
    old = {"modid": "old_mod", "name": "Old Mod", "version": "1.0", "mcversion": "1.12.2"}
    data = inspect(page, "old.jar", {"mcmod.info": json.dumps([old])})
    assert data["legacy"] and data["loader"] == "forge"
    expect(page.locator("#mod-report")).to_contain_text("inspection only")
    expect(page.locator("#mod-report")).to_contain_text("old_mod")
    expect(page.locator("#mod-profile")).to_have_value("forge:26.2")
    expect(page.locator("#mod-use")).to_have_count(0)
    expect(page.locator("#mod-build")).to_be_disabled()
    expect(page.locator("#mod-quick")).to_be_hidden()
    fits(page)
    page.locator("#mod-clear").click()
    expect(page.locator("#mod-quick")).to_be_visible()
    expect(page.locator("#mod-build")).to_be_enabled()
    data = inspect(
        page, "example.zip", {"manifest.json": PACK, "overrides/mods/unused.jar": b"ignored"}
    )
    assert data["kind"] == "modpack" and data["count"] == 2
    expect(panel).to_contain_text("Demo Pack")
    expect(page.locator("#mod-dependency")).to_be_visible()
    expect(page.locator("#mod-profile")).to_have_value("forge:" + GAME)
    expect(page.locator("#mod-use")).to_have_count(0)
    fits(page)
    data = inspect(page, "example.jar", {TOML: FORGE, "Demo.class": b"ignored"})
    assert data["kind"] == "mod" and data["mods"][0]["id"] == CHECKED
    expect(panel).to_contain_text(CHECKED)
    assert not list(f.workspace.iterdir()) and not compiler.called
    assert requests.count(API + "inspect") == 3
    fits(page)

    profile = page.locator("#mod-profile")
    name = page.locator("#mod-name")
    key = page.locator("#mod-id")
    dependency = page.locator("#mod-dependency")
    recipes = page.locator(".mod-recipe")
    expect(dependency).to_have_value("")
    expect(page.locator("#mod-origin option")).to_have_count(2)
    page.locator("#mod-origin").select_option(CHECKED)
    page.locator("#mod-use").click()
    expect(dependency).to_have_value(CHECKED)
    profile.select_option("fabric:" + GAME)
    page.locator("#mod-build").click()
    expect(page.locator("#hub-status")).to_contain_text("another loader")
    assert API + "build" not in requests
    # A common Forge range must prevent a build on the wrong game, even for the same loader.
    profile.select_option("forge:1.21.1")
    page.locator("#mod-build").click()
    expect(page.locator("#hub-status")).to_contain_text("another loader")
    assert API + "build" not in requests
    inspect(page, "range.jar", {JSON: {**FABRIC, "depends": {"minecraft": ">=1.21 <1.22"}}})
    expect(profile).to_have_value("fabric:1.21.1")
    profile.select_option("fabric:26.2")
    page.locator("#mod-build").click()
    expect(page.locator("#hub-status")).to_contain_text("another loader")
    assert API + "build" not in requests
    # A replacement that fails inspection must never offer the previous ID.
    invalid = inspect(page, "broken.jar", {TOML: "not valid TOML"}, expected=400)
    expect(page.locator("#hub-status")).to_contain_text(invalid["error"])
    expect(page.locator("#mod-report")).to_be_hidden()
    expect(page.locator("#mod-use")).to_have_count(0)
    expect(page.locator("#mod-origin")).to_have_count(0)
    expect(panel).not_to_contain_text("Demo trees")
    expect(dependency).to_have_value(CHECKED)
    assert not compiler.called and not list(f.workspace.iterdir())
    # A successful retry shows a fresh choice without losing the project.
    inspect(page, "readable.jar", {TOML: FORGE})
    expect(page.locator("#mod-use")).to_be_visible()
    page.locator("#mod-use").click()
    profile.select_option("forge:" + GAME)
    name.fill(PROJECT)
    expect(key).to_have_value(KEY)
    page.locator("#mod-example").click()
    expect(recipes).to_have_count(1)
    expect(recipes.first.locator(".mod-output")).to_have_value("minecraft:flint")
    recipes.first.get_by_role("button", name="Remove recipe").click()
    expect(recipes).to_have_count(0)
    before = recipes.count()
    page.locator("#mod-add-recipe").click()
    expect(recipes).to_have_count(before + 1)
    recipe = recipes.last
    page.locator("#mod-build").click()
    expect(recipe.locator(".mod-inputs")).to_be_focused()
    expect(page.locator("#hub-status")).to_contain_text("Recipe 1")
    recipe.locator(".mod-inputs").fill("sand")
    page.locator("#mod-build").click()
    expect(recipe.locator(".mod-output")).to_be_focused()
    recipe.locator(".mod-output").fill("glass")
    recipe.locator(".mod-count").fill("1.5")
    page.locator("#mod-build").click()
    expect(recipe.locator(".mod-count")).to_be_focused()
    recipe.locator(".mod-count").fill("2")
    page.locator("#mod-add-recipe").click()
    recipes.last.locator(".mod-inputs").fill("minecraft:sand")
    recipes.last.locator(".mod-output").fill("dirt")
    page.locator("#mod-build").click()
    expect(page.locator("#hub-status")).to_contain_text("already appear in recipe 1")
    expect(recipes.last.locator(".mod-inputs")).to_be_focused()
    assert API + "build" not in requests and not compiler.called
    recipes.last.get_by_role("button", name="Remove recipe").click()
    fits(page)
    first = build(page, f.workspace)
    assert not first["pack"]
    expect(panel).to_contain_text("sand → 2 × glass")
    expect(page.locator("#mod-location")).to_have_text(str(f.workspace / first["folder"]))
    expect(page.locator("#mod-copy-zip")).to_have_count(0)
    page.locator("#mod-copy-jar").click()
    expect(page.locator("#hub-status")).to_contain_text("path copied")
    assert page.evaluate("window.copied") == str(f.workspace / first["jar"])
    listed = requests.count("/api/builds")
    with page.expect_response("**/api/builds/reveal") as sent:
        page.locator("#mod-folder").click()
    assert sent.value.ok and sent.value.request.post_data_json == {"id": first["reveal_id"]}
    assert requests.count("/api/builds") == listed
    reveal.assert_called_once()
    expect(page.locator("#hub-status")).to_contain_text("PrivateMod.java")
    original = f.workspace / first["jar"]
    check_recipe(original, 2)
    contents = original.read_bytes()
    assert compiler.call_count == 1
    # The user must explicitly send any AI request. Preserve their existing draft.
    page.locator("#mod-ai").click()
    expect(panel).to_be_visible()
    expect(prompt).to_have_value(DRAFT)
    expect(panel).to_contain_text("already has a draft")

    with page.expect_response("**" + API + "read") as read:
        page.locator("#mod-edit").click()
    assert read.value.ok
    expect(profile).to_have_value("forge:" + GAME)
    expect(name).to_have_value(PROJECT)
    expect(key).to_have_value(KEY)
    expect(dependency).to_be_visible()
    expect(dependency).to_have_value(CHECKED)
    expect(recipe.locator(".mod-output")).to_have_value("minecraft:glass")
    expect(recipe.locator(".mod-count")).to_have_value("2")
    recipe.locator(".mod-count").fill("3")
    second = build(page, f.workspace)
    assert second["folder"] != first["folder"] and original.read_bytes() == contents
    assert compiler.call_count == 2
    check_recipe(f.workspace / second["jar"], 3)
    page.locator("#mod-builds").click()
    shelf = page.locator("#build-shelf")
    expect(shelf).to_be_visible()
    fresh = shelf.locator("article").filter(has_text=second["entry"])
    expect(fresh.locator(".shelf-edit-mod")).to_be_visible()
    fits(page)
    fresh.locator(".shelf-edit-mod").click()
    expect(shelf).to_be_hidden()
    expect(panel).to_be_visible()
    expect(recipe.locator(".mod-count")).to_have_value("3")
    fits(page)
    page.locator("#hub-close").click()
    expect(panel).to_be_hidden()

    expect(prompt).to_be_visible()
    expect(prompt).to_have_value(DRAFT)
    prompt.fill("")
    page.evaluate("selectWorkspace('home')")
    open_workshop()
    profile.select_option("fabric:" + GAME)
    name.fill("A" * 64)
    key.fill("paper_boat")
    empty = build(page, f.workspace)
    assert empty["pack"]
    expect(panel).to_contain_text("This starter has no recipes")
    page.locator("#mod-new").click()
    profile.select_option("fabric:" + GAME)
    standalone = build(page, f.workspace, "#mod-quick")
    assert standalone["pack"]
    expect(panel).to_contain_text("gravel + stick → 2 × flint")
    expect(panel).to_contain_text("1 recipe")
    page.locator("#mod-copy-zip").click()
    expect(page.locator("#hub-status")).to_contain_text("ZIP path copied")
    assert page.evaluate("window.copied") == str(f.workspace / standalone["pack"])
    page.evaluate("window.failCopy=true")
    page.locator("#mod-copy-jar").click()
    expect(page.locator("#hub-status")).to_contain_text("Path selected")
    assert page.evaluate("String(getSelection())") == str(f.workspace / standalone["jar"])
    fits(page)
    with zipfile.ZipFile(f.workspace / standalone["jar"]) as jar:
        recipe_data = json.loads(jar.read("data/my_private_mod/recipes/craft_1.json"))
        assert recipe_data["result"] == {"item": "minecraft:flint", "count": 2}
    with zipfile.ZipFile(f.workspace / standalone["pack"]) as pack:
        assert "overrides/mods/" + Path(standalone["jar"]).name in pack.namelist()
    page.locator("#mod-ai").click()
    expect(panel).to_be_hidden()
    expect(prompt).to_be_visible()
    assert standalone["entry"] in prompt.input_value()
    assert prompt.input_value().startswith("/build ")
    assert len(script_loads) == 1
    assert not f.provider.received and not failures, failures
    assert requests.count(API + "build") == compiler.call_count == 4
    stored = page.evaluate("JSON.stringify([localStorage,sessionStorage])")
    for private in (DRAFT, PROJECT, first["entry"], second["entry"], standalone["entry"]):
        assert private not in stored
    print("Workshop passed", page.viewport_size, "javac" if REAL_JAVA else "fixture compiler")


def main():
    with (
        tempfile.TemporaryDirectory() as root,
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
        patch.dict(os.environ, HOME=root, JARVIS_QWEN4_HOME=str(Path(root) / "qwen")),
        ExitStack() as stack,
    ):
        for service in (
            "BackgroundJobs",
            "protection.Protection",
            "learning_web.LearningJobs",
            "InboxWatcher",
        ):
            stack.enter_context(patch(f"jarvis.web.{service}.start"))
        for width, height in ((1366, 820), (390, 844), (320, 640)):
            fixture = WebTests()
            fixture.setUp()
            try:
                with (
                    patch("jarvis.build_shelf._portal_available", return_value=True),
                    patch("jarvis.build_shelf._show_folder") as reveal,
                    browser.new_context(
                        viewport=dict(width=width, height=height), service_workers="block"
                    ) as context,
                    patch(
                        "jarvis.mod_compile.compile_source", side_effect=compile_fixture
                    ) as compiler,
                ):
                    exercise(context.new_page(), fixture, compiler, reveal)
            finally:
                fixture.tearDown()
                fixture.doCleanups()


if __name__ == "__main__":
    main()
