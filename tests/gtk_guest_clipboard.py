"""Exercise a fake clipboard password on an isolated Xvfb server only."""

import importlib.util
import os
import time
from pathlib import Path


def main():
    if (
        os.getenv("JARVIS_ASK_ISOLATED") != "xvfb"
        or os.getenv("WAYLAND_DISPLAY")
        or os.getenv("GDK_BACKEND") != "x11"
    ):
        raise RuntimeError("Use a disposable Xvfb session.")
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gtk

    spec = importlib.util.spec_from_file_location(
        "guest_clipboard", Path(__file__).parents[1] / "scripts/guest_clipboard.py"
    )
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    helper.DURATION_MS = 250
    app = Adw.Application(
        application_id="local.jarvis.GuestTest", flags=Gio.ApplicationFlags.NON_UNIQUE
    )
    assert app.register()
    loop = GLib.MainContext.default()

    def wait(test):
        end = time.monotonic() + 3
        while not test():
            assert time.monotonic() < end
            loop.iteration(False)
            time.sleep(0.002)

    def widgets(root):
        yield root
        child = root.get_first_child()
        while child:
            yield from widgets(child)
            child = child.get_next_sibling()

    for mode in ("expire", "close", "replace", "error", "decline"):
        reads = []

        def fake():
            reads.append(True)
            if mode == "error":
                raise PermissionError("synthetic-private-marker")
            return "synthetic-private-marker"

        window = helper.build_window(app, fake)
        window.present()
        wait(window.get_mapped)
        clip = window.get_clipboard()
        clip.set("unrelated-content")
        initial = clip.get_content()
        button = next(
            w
            for w in widgets(window)
            if isinstance(w, Gtk.Button) and w.get_label() == "Copy password"
        )
        assert not reads
        if mode == "decline":
            window.close()
            assert clip.get_content() is initial and not reads
            continue
        button.emit("clicked")
        assert reads == [True]
        for widget in widgets(window):
            if isinstance(widget, Gtk.Label):
                assert "synthetic-private-marker" not in widget.get_text()
        if mode == "error":
            assert clip.get_content() is initial
            window.close()
            continue
        received = []
        clip.read_text_async(None, lambda c, r, *_: received.append(c.read_text_finish(r)))
        wait(lambda: received)
        assert received == ["synthetic-private-marker"]
        if mode == "replace":
            clip.set("other")
            other = clip.get_content()
        if mode == "close":
            window.close()
        wait(lambda: not window.get_visible())
        if mode == "replace":
            assert clip.get_content() is other
        else:
            assert clip.get_content() is None
    print("Passed synthetic claim, no display, cancel, error, replacement, close and expiry.")


if __name__ == "__main__":
    main()
