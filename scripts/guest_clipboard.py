#!/usr/bin/python3 -I
"""Show the laptop owner a native prompt. Never pass the guest password through JARVIS."""

import os
import re
import resource
import stat
import sys
from contextlib import ExitStack
from pathlib import Path
from types import ModuleType

DURATION_MS = 60_000


def trusted(fd, directory=True):
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise PermissionError
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise PermissionError
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= 262144:
        raise PermissionError


def manager_module(home):
    """Verify the installed owner's source, including parent permissions. Skip bytecode."""
    path = home / "Desktop/model-chat/manage.py"
    with ExitStack() as stack:

        def checked(name, parent=None, directory=True):
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(name, flags | (os.O_DIRECTORY if directory else 0), dir_fd=parent)
            stack.callback(os.close, fd)
            trusted(fd, directory)
            return fd

        root = checked(home)
        checked(".config", root)
        folder = checked("model-chat", checked("Desktop", root))
        fd = checked("manage.py", folder, False)
        source = os.read(fd, 262145)
        if len(source) != os.fstat(fd).st_size:
            raise PermissionError
    module = ModuleType("_local_model_chat")
    module.__file__ = str(path)
    exec(compile(source, path, "exec"), module.__dict__)
    return module


def current_password():
    # The manager enforces a 0700 config directory and a 0600, regular,
    # single-linked file opened with O_NOFOLLOW on every explicit request.
    manager = manager_module(Path.home())
    if manager.CONFIG != Path.home() / ".config/model-chat":
        raise PermissionError
    value = manager.password()
    if type(value) is not str or not re.fullmatch(r"[!-~]{14,80}", value):
        raise ValueError
    return value


class ClipboardLease:
    def __init__(self, clipboard):
        self.clipboard = clipboard
        self.provider = None

    def claim(self, provider):
        if not self.clipboard.set_content(provider):
            return False
        self.provider = provider
        return self.owned()

    def owned(self):
        return (
            self.provider is not None
            and self.clipboard.is_local()
            and self.clipboard.get_content() is self.provider
        )

    def release(self):
        if self.owned():
            self.clipboard.set_content(None)
        self.provider = None


def build_window(app, fetch=current_password):
    from gi.repository import Adw, Gdk, GLib, Gtk

    window = Adw.ApplicationWindow(application=app, title="Model Chat")
    window.set_default_size(378, 210)
    window.set_resizable(False)
    toolbar = Adw.ToolbarView()
    toolbar.add_top_bar(Adw.HeaderBar())
    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
    for side in ("start", "end", "bottom"):
        getattr(body, "set_margin_" + side)(20)
    title = Gtk.Label(label="Copy guest password?")
    title.add_css_class("title-2")
    body.append(title)
    note = Gtk.Label(
        label="The password stays on this laptop’s clipboard for up to 60 seconds. Clipboard managers may keep a copy.",
        wrap=True,
        max_width_chars=38,
        justify=Gtk.Justification.CENTER,
    )
    body.append(note)
    actions = Gtk.Box(spacing=10, homogeneous=True)
    copy = Gtk.Button(label="Copy password")
    copy.add_css_class("suggested-action")
    cancel = Gtk.Button(label="Cancel")
    actions.append(cancel)
    actions.append(copy)
    body.append(actions)
    toolbar.set_content(body)
    window.set_content(toolbar)
    lease = ClipboardLease(window.get_clipboard())
    timer = None

    def closing(*_):
        nonlocal timer
        if timer is not None:
            GLib.source_remove(timer)
            timer = None
        lease.release()
        return False

    def expire():
        nonlocal timer
        timer = None
        window.close()
        return False

    def approve(*_):
        nonlocal timer
        if timer is not None:
            return
        try:
            provider = Gdk.ContentProvider.new_union(
                [
                    Gdk.ContentProvider.new_for_value(fetch()),
                    Gdk.ContentProvider.new_for_bytes(
                        "x-kde-passwordManagerHint", GLib.Bytes.new(b"secret")
                    ),
                ]
            )
            if not lease.claim(provider):
                raise RuntimeError
        except Exception:
            lease.release()
            title.set_text("Couldn’t copy password")
            note.set_text("Check the local Model Chat installation and its password file.")
            return
        timer = GLib.timeout_add(DURATION_MS, expire)
        title.set_text("Guest password copied")
        note.set_text(
            "Leave this open while you paste. Closing clears the password if it still belongs to this window."
        )
        copy.set_visible(False)
        cancel.set_label("Clear now and close")
        cancel.grab_focus()

    def key_pressed(_, key, *unused):
        if key == Gdk.KEY_Escape:
            window.close()
            return True
        return False

    keys = Gtk.EventControllerKey.new()
    keys.connect("key-pressed", key_pressed)
    window.add_controller(keys)
    copy.connect("clicked", approve)
    cancel.connect("clicked", lambda *_: window.close())
    window.connect("close-request", closing)
    cancel.grab_focus()
    return window


def main():
    if len(sys.argv) != 1:
        return 2
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio

    app = Adw.Application(
        application_id="local.jarvis.GuestClipboard", flags=Gio.ApplicationFlags.DEFAULT_FLAGS
    )

    def present(application):
        window = application.get_active_window() or build_window(application)
        window.present()

    app.connect("activate", present)
    return app.run(["guest-clipboard"])


if __name__ == "__main__":
    raise SystemExit(main())
