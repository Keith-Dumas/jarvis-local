"""Synthetic GTK smoke test. Only run on a dedicated Xvfb display with an isolated bus."""

import os
import runpy
import tempfile
import threading
import time
from pathlib import Path


def main():
    if (
        os.getenv("JARVIS_ASK_ISOLATED") != "xvfb"
        or os.getenv("WAYLAND_DISPLAY")
        or os.getenv("GDK_BACKEND") != "x11"
    ):
        raise RuntimeError("Requires the disposable Xvfb session documented in ASK_DESKTOP.md")
    a = runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "ask_desktop.py"))
    Adw, Gio = a["gtk_modules"]()
    from gi.repository import GLib, Gtk

    loop = GLib.MainContext.default()
    if os.getenv("GSETTINGS_BACKEND") != "memory":
        raise RuntimeError("The shortcut test requires an isolated, in-memory GNOME profile.")
    setup_module = runpy.run_path(
        str(Path(__file__).parents[1] / "scripts" / "ask_desktop_setup.py")
    )
    setup = setup_module["setup"]
    keys = Gio.Settings.new(setup_module["MEDIA"])
    paths = setup_module["PATHS"]
    with tempfile.TemporaryDirectory() as temp:
        target = Path(temp) / "local.jarvis.Ask.desktop"
        assert "Installed" in setup("install", target)
        assert "Verified" in setup("check", target)
        assert "unchanged" in setup("install", target)
        assert keys.get_strv(paths) == [setup_module["BINDING"]]
        assert not setup_module["binding"](setup_module["BINDING"]).get_boolean(
            "enable-in-lockscreen"
        )
        setup("remove", target)
        assert not target.exists() and not keys.get_strv(paths)
        other = setup_module["PREFIX"] + "synthetic/"
        keys.set_strv(paths, [other])
        setup_module["binding"](other).set_string("binding", "<Alt><Super>j")
        assert "launcher only" in setup("install", target)
        assert keys.get_strv(paths) == [other]
        setup("remove", target)
        assert keys.get_strv(paths) == [other]
        target.write_text("unrelated")
        try:
            setup("install", target)
        except ValueError:
            assert target.read_text() == "unrelated"
        else:
            raise AssertionError("An unrelated desktop file was replaced")
    print("Passed GNOME shortcut install, conflict, preservation, removal and lock screen checks.")
    app = Adw.Application(
        application_id="local.jarvis.AskSynthetic", flags=Gio.ApplicationFlags.NON_UNIQUE
    )
    assert app.register()

    def wait(condition):
        end = time.monotonic() + 2.5
        while not condition():
            assert time.monotonic() < end
            loop.iteration(False)
            time.sleep(0.002)

    def widgets(root):
        yield root
        child = root.get_first_child()
        while child:
            yield from widgets(child)
            child = child.get_next_sibling()

    called = []
    started = threading.Event()

    def fake(prompt, cancel):
        called.append(prompt)
        if len(called) > 1:
            started.set()
            cancel.wait(2)
        return "Synthetic response", False

    window = a["build_window"](app, fake)
    window.present()
    wait(window.get_mapped)
    controls = list(widgets(window))
    buttons = {w.get_label(): w for w in controls if isinstance(w, Gtk.Button)}
    source, result = [w.get_buffer() for w in controls if isinstance(w, Gtk.TextView)]
    prompt = next(w for w in controls if isinstance(w, Gtk.Entry))
    task = next(w for w in controls if isinstance(w, Gtk.DropDown))
    status = next(w for w in controls if isinstance(w, Gtk.Label) and "No web" in w.get_text())

    def contents(buf):
        return buf.get_text(*buf.get_bounds(), True)

    # Construct and cancel the real GTK picker in the isolated account. Nothing is selected.
    picker = Gio.Cancellable()
    chosen = []
    a["pick_local_file"](window, picker, chosen.append)
    GLib.timeout_add(250, lambda: picker.cancel() or False)
    wait(lambda: chosen)
    assert chosen == [None] and not called and not contents(source)
    wait(lambda: window.get_width() > 0)
    assert window.get_width() < 640
    print("Passed native file picker cancellation and desktop width checks.")

    clip = window.get_clipboard()
    clip.set("Synthetic email")
    assert not contents(source) and not called
    buttons["Paste"].emit("clicked")
    wait(lambda: contents(source) == "Synthetic email")
    assert not called
    source.set_text("Edited text only")
    prompt.set_text("Use short sentences")
    task.set_selected(1)
    buttons["Ask JARVIS"].emit("clicked")
    wait(lambda: contents(result) == "Synthetic response")
    assert (
        len(called) == 1 and "Edited text only" in called[0] and "Synthetic email" not in called[0]
    )
    assert "Summarize" in called[0] and "Use short sentences" in called[0]
    result.set_text("Revised result")
    buttons["Copy result"].emit("clicked")
    received = []
    clip.read_text_async(None, lambda c, r, *_: received.append(c.read_text_finish(r)))
    wait(lambda: received)
    assert received == ["Revised result"]
    buttons["Clear"].emit("clicked")
    assert not contents(source) and not contents(result) and not prompt.get_text()
    window.get_display().get_primary_clipboard().set("Selected words")
    buttons["Use selection"].emit("clicked")
    wait(lambda: contents(source) == "Selected words")
    buttons["Ask JARVIS"].emit("clicked")
    wait(started.is_set)
    assert buttons["Ask JARVIS"].get_label() == "Stop"
    buttons["Ask JARVIS"].emit("clicked")
    wait(lambda: status.get_text() == "Stopped.")
    assert not contents(result)
    window.close()
    print(
        "Passed GTK startup, explicit clipboard import, edits, local action, copy, clear, selection, stop."
    )

    print("Testing desktop-specific handoffs with isolated handlers.")

    # Register no handler. A one-call fixture provides an explicit Gio.AppInfo
    # instance so the test can never launch a real browser or email client.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        article = root / "synthetic.html"
        article.write_text("<p>Public sample <b>selection</b>.</p><script>Private</script>")
        paths = [
            Gio.File.new_for_path(str(article)),
            Gio.File.new_for_uri("https://example.org/test.txt"),
            None,
        ]
        record = root / "mail.args"
        fake_mail = root / "capture.py"
        fake_mail.write_text(
            "from pathlib import Path\nimport sys\nPath(__file__).with_name('mail.args').write_text(repr(sys.argv[1:]))\n"
        )
        target = Gio.AppInfo.create_from_commandline(
            f"/usr/bin/python3 -I {fake_mail}",
            "Synthetic mail",
            Gio.AppInfoCreateFlags.SUPPORTS_URIS,
        )
        requests = []
        local = []

        def pick(parent, cancellable, callback):
            requests.append((parent, cancellable))
            callback(paths.pop(0))

        def local_model(value, _):
            local.append(value)
            return ("A short reply", False)

        win = a["build_window"](app, local_model, pick_file=pick, mail_app=lambda: target)
        win.present()
        wait(win.get_mapped)
        widgets2 = list(widgets(win))
        source, result = [w.get_buffer() for w in widgets2 if isinstance(w, Gtk.TextView)]
        buttons = {w.get_label(): w for w in widgets2 if isinstance(w, Gtk.Button)}
        status = next(w for w in widgets2 if isinstance(w, Gtk.Label) and "No web" in w.get_text())
        assert not requests and not local and not record.exists()

        def review(label, note):
            wait(win.get_visible_dialog)
            dialog = win.get_visible_dialog()
            assert note in dialog.get_body(), dialog.get_body()
            assert dialog.get_default_response() == "cancel"
            preview = next(w for w in widgets(dialog) if isinstance(w, Gtk.TextView))
            assert not preview.get_editable()
            text = contents(preview.get_buffer())
            button = next(
                w for w in widgets(dialog) if isinstance(w, Gtk.Button) and w.get_label() == label
            )
            button.emit("clicked")
            wait(lambda: not win.get_visible_dialog())
            return text

        buttons["Open file…"].emit("clicked")
        assert review("Add text", "Only this text") == "Public sample selection."
        assert contents(source) == "Public sample selection."
        assert not local and len(requests) == 1
        buttons["Open file…"].emit("clicked")
        assert "local file" in status.get_text()
        buttons["Open file…"].emit("clicked")
        assert "No file selected" in status.get_text()
        assert contents(source) == "Public sample selection."
        label = next(
            w for w in widgets2 if isinstance(w, Gtk.Label) and w.get_text() == "Drop text here"
        )
        targets = label.get_parent().observe_controllers()
        drop = next(c for c in targets if isinstance(c, Gtk.DropTarget))
        assert not drop.get_preload()
        assert drop.emit("drop", "Ignored drop", 0.0, 0.0)
        assert review("Cancel", "Only this text") == "Ignored drop"
        assert contents(source) == "Public sample selection."
        assert drop.emit("drop", "Editor selection", 0.0, 0.0)
        assert review("Add text", "Only this text") == "Editor selection"
        assert contents(source) == "Public sample selection.\nEditor selection"
        assert not local
        buttons["Preview"].emit("clicked")
        displayed = review("Cancel", "local model only")
        assert not local
        assert "Private" not in displayed and "Public sample selection." in displayed
        buttons["Preview"].emit("clicked")
        assert review("Ask locally", "local model only") == displayed
        wait(lambda: contents(result) == "A short reply")
        assert local == [displayed]
        result.set_text("Edited mail &bcc=not-a-recipient@example.org")
        buttons["Email draft…"].emit("clicked")
        assert review("Cancel", "Synthetic mail") == contents(result)
        assert not record.exists() and len(local) == 1
        buttons["Email draft…"].emit("clicked")
        assert review("Open draft", "Synthetic mail") == contents(result)
        wait(lambda: record.exists() and record.stat().st_size)
        expected = a["mail_draft"](contents(result))[1]
        assert record.read_text() == repr([expected]), record.read_text()
        assert len(local) == 1
        win.close()
        mail_missing = a["build_window"](app, local_model, pick_file=pick, mail_app=lambda: None)
        mail_missing.present()
        wait(mail_missing.get_mapped)
        items = list(widgets(mail_missing))
        _, result = [w.get_buffer() for w in items if isinstance(w, Gtk.TextView)]
        result.set_text("Draft with no mail app installed")
        next(
            w for w in items if isinstance(w, Gtk.Button) and w.get_label() == "Email draft…"
        ).emit("clicked")
        assert any(isinstance(w, Gtk.Label) and "No default mail" in w.get_text() for w in items)
        assert len(local) == 1 and record.read_text() == repr([expected])
        mail_missing.close()
    print(
        "Passed explicit local imports, selection drop, exact model preview, cancellation and recipient-free email draft handoff."
    )


if __name__ == "__main__":
    main()
