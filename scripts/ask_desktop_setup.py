"""Install or remove this user's GNOME launcher and an unclaimed key binding."""

import argparse
import os
import re
import stat
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, Gtk  # noqa: E402

APP = "local.jarvis.Ask"
KEY = "<Super><Alt>j"
PREFIX = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/"
BINDING = PREFIX + "ask-jarvis/"
MEDIA = "org.gnome.settings-daemon.plugins.media-keys"
PATHS = "custom-keybindings"
SCRIPT = Path(__file__).resolve().with_name("ask_desktop.py")
ICON = SCRIPT.parents[1] / "src/jarvis/static/jarvis.svg"
TARGET = Path.home() / ".local/share/applications" / (APP + ".desktop")


def command():
    if not SCRIPT.is_file() or not re.fullmatch(r"[a-zA-Z0-9_ ./+-]+", str(SCRIPT)):
        raise ValueError("Check the checkout path and desktop helper.")
    return f'/usr/bin/python3 -I -B "{SCRIPT}"'


def launcher():
    return (
        "[Desktop Entry]\nType=Application\nName=Ask JARVIS\n"
        "Comment=Summarize, rewrite, explain or draft a reply using your local model\n"
        f"Exec={command()}\nIcon={ICON}\nTerminal=false\n"
        "Categories=Utility;\nKeywords=AI;Email;Writing;Clipboard;Summary;\n"
        "StartupNotify=true\n"
    )


def binding(path):
    return Gio.Settings.new_with_path(MEDIA + ".custom-keybinding", path)


def matches(active):
    return dict(
        name=active.get_string("name"),
        binding=active.get_string("binding"),
        command=active.get_string("command"),
    ) == dict(name="Ask JARVIS", binding=KEY, command=command()) and not active.get_boolean(
        "enable-in-lockscreen"
    )


def conflict(paths):
    """Conservatively skip installation if another global grab cannot be checked."""
    source = Gio.SettingsSchemaSource.get_default()
    target = Gtk.accelerator_parse(KEY)

    def claimed(value):
        return "<" in value and Gtk.accelerator_parse(value) == target

    for name in source.list_schemas(True)[0]:
        if not any(
            part in name for part in ("keybinding", "shortcut", "media-keys", "mutter", "keyboard")
        ):
            continue
        group = Gio.Settings.new(name)
        for key in source.lookup(name, True).list_keys():
            v = group.get_value(key)
            if v.get_type_string() == "s" and claimed(v.unpack()):
                return True
            if v.get_type_string() == "as" and any(map(claimed, v.unpack())):
                return True
    global_schema = "org.gnome.settings-daemon.global-shortcuts"
    if source.lookup(global_schema, True) and Gio.Settings.new(global_schema).get_strv(
        "applications"
    ):
        return True  # An app may have registered another portal shortcut.
    for path in paths:
        if not re.fullmatch(r"/[a-zA-Z0-9._/-]+/", path) or "//" in path:
            return True
        if path != BINDING and claimed(binding(path).get_string("binding")):
            return True
    return False


def clear_binding(entry):
    for key in ("binding", "command", "name", "enable-in-lockscreen"):
        entry.reset(key)
    Gio.Settings.sync()


def setup(action, target=TARGET):
    content = launcher()
    main = Gio.Settings.new(MEDIA)
    entry = binding(BINDING)
    paths = main.get_strv(PATHS)
    present = BINDING in paths
    if present and not matches(entry):
        raise ValueError(
            "The shortcut was customized. Leave it unchanged and check GNOME Settings."
        )
    exists = os.path.lexists(target)
    if exists:
        st = target.lstat()
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_nlink != 1
            or st.st_size > 4096
            or target.read_text() != content
        ):
            raise ValueError("The launcher belongs to another installation. It was left untouched.")
    if action == "remove":
        if present:
            if not main.set_strv(PATHS, [path for path in paths if path != BINDING]):
                raise ValueError("Couldn't remove the GNOME shortcut.")
            Gio.Settings.sync()
            clear_binding(entry)
        if exists:
            target.unlink()
        return "Removed Ask JARVIS desktop integration."
    taken = conflict(paths)
    if action == "check":
        if not exists or not present or taken:
            raise ValueError("No verified Ask JARVIS shortcut. Check GNOME Settings → Keyboard.")
        return "Verified Ask JARVIS launcher and Super+Alt+J in GNOME settings."
    if not exists:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with target.open("x") as f:
            f.write(content)
    if present:
        return "Existing shortcut unchanged."
    if (
        taken
        or not main.is_writable(PATHS)
        or any(
            entry.get_user_value(key) is not None or not entry.is_writable(key)
            for key in ("name", "command", "binding", "enable-in-lockscreen")
        )
    ):
        return "Installed the launcher only. Choose a free shortcut in GNOME Settings."
    entry.delay()
    ok = (
        entry.set_string("name", "Ask JARVIS")
        and entry.set_string("command", command())
        and entry.set_boolean("enable-in-lockscreen", False)
        and entry.set_string("binding", KEY)
    )
    if not ok:
        entry.revert()
        raise ValueError("GNOME couldn't configure this shortcut.")
    entry.apply()
    Gio.Settings.sync()
    if (
        not matches(entry)
        or main.get_strv(PATHS) != paths
        or not main.set_strv(PATHS, paths + [BINDING])
    ):
        clear_binding(binding(BINDING))
        raise ValueError("Shortcut settings changed during installation. Launcher installed only.")
    Gio.Settings.sync()
    return "Installed Ask JARVIS. Use Super+Alt+J or the Applications menu."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "check", "remove"))
    args = parser.parse_args()
    os.umask(0o077)
    try:
        print(setup(args.action))
    except (ValueError, OSError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
