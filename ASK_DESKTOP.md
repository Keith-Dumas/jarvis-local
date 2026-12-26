# Ask JARVIS from another app

**Copy text, press Super + Alt + J, then click Paste.** Super is the Windows
key on most keyboards. You can also search for **Ask JARVIS** in GNOME’s
Applications menu. The window starts empty and leaves your original app
open.

1. Pick a source below. After a file or text drop, check the plain-text
   preview and choose **Add text** or **Cancel**. Adding text appends it to
   any text already in the window. Use **Clear** to start fresh.
2. Edit the passage and remove sensitive details. Choose a task, such as
   **Draft a reply**, **Summarize**, **Rewrite**, **Explain**,
   **Find action items**, **Check an article**, **Explain an error** or
   **Custom**. Add a direction such as “Thank them and ask for Thursday.”
3. Use **Preview** to check the exact request, including its task instructions,
   then choose **Ask locally**. For a shortcut, press **Ctrl + Enter** or
   click **Ask JARVIS** after editing. **Stop** cancels a running request.
4. Review and edit the answer. **Copy result** lets you paste it back while
   the helper stays open. For a new email, see the draft option below.
5. **Clear** empties the text, directions and answer. It leaves the clipboard
   unchanged. **Escape** dismisses a preview, stops a request or closes an
   idle helper.

## Choose your app

| App | How to start | What gets added |
|---|---|---|
| Thunderbird or another email app | Save one message as `.eml`, then choose **Open file…** | The message body. The helper prefers plain text and skips attachments and envelope headers. Review any quoted history in the body. |
| Firefox, Brave or another browser | Drag highlighted text onto **Drop text here**, or choose **Open file…** for a saved `.html` or `.htm` page | The selection or extracted text. No browser extension or page access is required. **Check an article** separates claims from evidence in that excerpt. It cannot independently verify facts online. |
| Editor or terminal | Copy an error, or open a UTF-8 `.log`, `.txt` or `.md` file | Plain text for explanation or rewriting. **Explain an error** suggests checks without running commands. |
| Webmail, office suite or other app | Select a passage and click **Use selection**, or copy it and click **Paste** | Only text. If the active selection is stale or unavailable, clear the window and use **Paste** instead. |

The [local file picker](https://docs.gtk.org/gtk4/class.FileDialog.html)
accepts one regular file up to 512 KiB. It skips symbolic links and refuses
web URLs. Saved pages are parsed as text. Scripts, images and external links
are never run or fetched. Text normally hidden by a stylesheet can still
appear. Check the preview. If a page, attachment-heavy message or long file
will not open, copy just the passage you want. The original file is unchanged.

### Open a new email draft

Choose **Email draft…** on the result, check the body and the named mail
app, then click **Open draft**. Cancel leaves your result intact. This
[mailto handoff](https://datatracker.ietf.org/doc/html/rfc6068) opens a new
composition with no recipients, headers or attachments supplied by JARVIS.
Choose recipients, review and send in the email app yourself. To reply
inside an existing thread, use **Copy result** in that thread.

Your mail app may sync or save a draft. Systems that launch email through
a command line may expose the encoded body to other local processes. Use
copy and paste for long drafts, sensitive content or a missing email app.
The destination app may add its own signature or settings.

## What the model receives

Only the selected action, edited text and optional directions go to the
laptop model over the scoped loopback agent connection. The task uses solo
mode, no tool access and a temporary result consumed on retrieval. It does
not use the public guest site, guest activity viewer, a web search,
conversation history or the Inbox. It never reads the clipboard on launch,
monitors other windows, types into another application or sends email.

The current draft stays in the window while it is open. Clipboard history
software may retain anything you copy. Check the preview and keep passwords,
API keys and personal data you do not want processed out of the box.

If the local agent is unavailable, open JARVIS Local and check agent access.
The laptop must have a free model slot. Wait for an active task to finish or
stop it in JARVIS before retrying. Long text may need splitting to leave room
for the prompt and answer. The scoped task allows 48,000 characters including
instructions and formatting. Model context can impose a smaller limit.

## Guest password copy

The guest password control opens a separate confirmation window on the laptop.
Click **Copy password** there to copy from the local Model Chat manager. Paste
while the window stays open. Closing it or reaching 60 seconds clears the
clipboard only if this window still owns the copied item. Later clipboard
contents are left alone. Other apps or clipboard history may retain copies.
The browser receives no password. The timer affects clipboard ownership,
not the password’s validity.

## Install, check or undo on this Ubuntu GNOME account

The desktop helper uses the system Python with GTK 4.10 or newer, PyGObject
and libadwaita 1.5 or newer. Run from the JARVIS repository root as the signed-in desktop
user. Use the following commands separately.

```sh
/usr/bin/python3 -IB scripts/ask_desktop_setup.py install
/usr/bin/python3 -IB scripts/ask_desktop_setup.py check
/usr/bin/python3 -IB scripts/ask_desktop_setup.py remove
```

Setup checks GNOME’s existing shortcuts. It can leave the launcher available
without assigning a key if there is a conflict. To choose your own shortcut,
open [GNOME Keyboard settings](https://help.gnome.org/gnome-help/keyboard-shortcuts-set.html)
and use the command from the installed desktop entry. Launchers are specific
to the checkout location. Remove before moving the checkout. The remove
command preserves customized settings and unrelated launchers.

## Isolated checks

The first two checks use synthetic inputs. The GTK checks need a disposable
Xvfb display, a private session bus and in-memory settings. Run only in that
environment so test strings never enter your real clipboard.

```sh
.venv/bin/python -IB -m unittest discover -s tests -p test_ask_desktop.py
.venv/bin/python -IB -m unittest discover -s tests -p test_guest_clipboard.py
for test in tests/gtk_ask_desktop.py tests/gtk_guest_clipboard.py; do
  test_home="$(mktemp -d)"
  env -u WAYLAND_DISPLAY -u DBUS_SESSION_BUS_ADDRESS -u XAUTHORITY \
    -u XDG_DATA_HOME -u XDG_CACHE_HOME -u XDG_CONFIG_HOME \
    HOME="$test_home" XDG_RUNTIME_DIR="$test_home" GDK_DEBUG=no-portals \
    GDK_BACKEND=x11 GSETTINGS_BACKEND=memory GSK_RENDERER=cairo \
    JARVIS_ASK_ISOLATED=xvfb xvfb-run -a dbus-run-session -- \
    /usr/bin/python3 -IB "$test"
  rm -rf -- "$test_home"
done
```
