# Start using JARVIS Local 3.1

You can open your library and search imported text before choosing a model.
Add a local chat model when you want answers based on those records. A second
computer, phone and GPU are optional for this first run.

[Find every screen](USER_GUIDE.md) · [Connect a model and check tool permissions](MODEL_TOOLS.md)
· [Build apps and find saved files](AI_APPS.md)

## 1. Install on Linux

Start in the folder containing `pyproject.toml`. Use your own Linux account
and a private directory outside any shared folder. You need Python 3.11 or
newer with `venv`, pip and SQLite with FTS5, plus a browser. The app uses
Linux file locks, Unix sockets and `/proc`. Native Windows is unsupported.
A Linux VM is an option to investigate on a Windows computer. Use the
browser inside the VM. GPU, USB and service integration in a VM or WSL
have not been verified.

Upgrading from an earlier version? Back up the library, stop the old
server when idle and install in a new directory. Keep the old installation
and the backup until you have verified the new version.

### Fresh install

Extract a trusted release to a new, writable folder. From the folder containing
`install.py`, run the following as your regular user. Choose **one** installation
method. The first command checks prerequisites without writing or downloading
anything. The second installs JARVIS using dependency wheels from PyPI.

```bash
python3 install.py --dry-run
python3 install.py
.venv/bin/jarvis --version
```

Expect `3.1.0`. The installer creates a private `.venv` and checks the
dependencies and launcher. It leaves existing environments alone. It does
not download models, initialize your library, scan files or start the server.
If Python cannot create the environment, install the matching `venv` package
with `ensurepip` through your distribution. If `.venv` already exists, check
its version or use a fresh release folder. Keep the old installation intact.

### Optional Compute setup

The normal install includes the **Compute** workspace. Keep the extracted
project folder for setup scripts. You can try a compression test on another
Linux PC without a model, a wallet or third-party miners. Follow
[Enroll a PC](COMPUTE.md#enroll-a-pc), then open **Compute → Offline
benchmark**. Agent and Compute permissions are independent.

The [laptop](COMPUTE.md#spare-laptop-compute) and
[pool](COMPUTE.md#pool-mining) trials have extra prerequisites. For
mixed-case Polygon address verification, use `python3 install.py --compute-payout`
instead of the regular installation command. For an existing environment,
use `.venv/bin/python -m pip install 'pycryptodomex==3.23.0'`. The optional
dependency validates address checksums. No mining starts during installation.

### Offline alternative

On an online Linux computer with matching Python version, architecture and
compatible system libraries, download the build and runtime wheels for this
release. Use a new directory and a trusted package source.

```bash
python3 -m pip download --only-binary=:all: --dest wheels \
  'setuptools>=75' wheel 'pypdf>=5,<7' 'ijson>=3.4,<4' 'Pillow>=12,<13'
```

Copy the complete `wheels` directory beside `install.py` on the offline
machine. Run these commands there. This mode disables the package index.
The dry run checks that the directory exists. The install checks the wheels.

```bash
python3 install.py --wheelhouse ./wheels --dry-run
python3 install.py --wheelhouse ./wheels
.venv/bin/jarvis --version
```

### Manual alternative

For a manual installation in a fresh folder, run
`python3 -m venv .venv` and `.venv/bin/python -m pip install .`. This route
uses your own pip settings and skips the installer's safeguards.
Run later commands from the project folder. In a new terminal, repeat any
environment settings you chose.

## 2. Open the app privately

On a **new installation**, initialize the database and start the web app
with automatic imports paused for the first look.

```bash
.venv/bin/jarvis init
JARVIS_IMPORT_WATCH=0 .venv/bin/jarvis serve --open
```

Leave the terminal running. If no browser opens, use the **private link**
printed in the terminal. It contains a credential. Never share it, include it
in screenshots or paste it into an issue. The server listens on this computer
at `127.0.0.1`, normally on port `8765`. Do not forward the port.

Open **Home**. An unavailable model is expected if you have not set one up.
Check the folder shown in **Library → Inbox and files → Imports** before you scan anything.
Use **Ctrl+C** in the terminal to stop the server, including before restarting
it with different settings. Closing the browser leaves the server running.

| Default location | What it holds |
| --- | --- |
| `~/JarvisInbox` | Files you choose to import. The web server normally watches this folder. |
| `~/.local/share/jarvis` | Private SQLite database, retained originals, credentials and local settings. |
| `~/JarvisWorkspace` | Files available to workspace tools. Keep credentials and unrelated files elsewhere. |

The settings `JARVIS_IMPORT_INBOX`, `JARVIS_HOME` and `JARVIS_WORKSPACE`
override those paths. Keep the three directories separate and use the
same settings for the web server and CLI. Changing a path does not migrate
existing data.

## 3. Find a sample document

On a new installation choose **Home → Try a sample note**. Review the
fictional note and choose **Upload to inbox**. After indexing, search
for `Fernlight` in **Library → Browse → Search**. If automatic scanning is
paused, use **Scan inbox now** in an otherwise empty test inbox. Open **More
tools** in the sidebar for **Inbox**, **Models**, **Tokens** and **Tools**.
Press **Ctrl+K** to find a feature by name.

To test with a file of your own instead, try the following steps.

1. Save a plain text file containing “The garden contains silvermaple flowers”
   in the inbox. For this test use an empty inbox with only the sample file.
2. In **Library → Inbox and files → Imports**, choose **Scan inbox now**. A manual scan checks
   the whole inbox, including when automatic watching is off.
3. In **Library → Browse → Search**, search for `silvermaple`. Open the hit and verify
   the sentence and source filename. You can also search from a second
   terminal without loading an embedding model.

```bash
.venv/bin/jarvis search silvermaple --text-only
```

When ready for automatic discovery, stop the first server and start
`.venv/bin/jarvis serve --open` without the one-time watch override.
Read [Import your own exports](EXPORT_GUIDE.md) before adding personal files.
It covers service-specific downloads, account matching and what remains
after a file leaves the inbox. Importing does not train a model.

## 4. Add a local chat model

For a first chat, use a locally installed Ollama server on the same Linux
computer. JARVIS defaults to `http://127.0.0.1:11434`. Keep it on loopback
and choose a downloaded local model. If Ollama is installed but stopped,
start `ollama serve` in its own terminal. Skip that command if the service
is already running.

Check for an existing model with `ollama list`. If you want the smaller
example below and it is missing, `ollama pull qwen3.5:4b` downloads it.
Check the model's license, storage and memory requirements first. You only
need one chat model to begin.

```bash
.venv/bin/jarvis ask "Give me a one-sentence greeting." --model qwen3.5:4b --no-stream
```

Open **Settings → Models and tools → Models** and choose **Refresh availability**.
Start a new **Chat** and select the same model below the message box. Use
**Inbox** to search for `Fernlight` or `silvermaple`, choose **Ask about
this** and ask for a one-sentence summary. Check the source behind the answer.
Model quality and tool support vary.

- **A larger model** such as `qwen3.5:9b` is an option if your machine can
  run it. The automatic router can choose different installed models. For a
  fixed default, restart with the command below, substituting your installed
  model name if needed.
- **Text search** works on its own. Optional semantic search uses a local
  embedding model, configured by `JARVIS_EMBED_MODEL` and defaulting to
  `embeddinggemma`.
- **Native Qwen 4** uses a separately installed llama.cpp runner, specific
  GGUF shards and verification metadata. The Python package does not
  provide them. The agent panel's laptop coordinator requires its native
  Qwen 4 profile. **Build here** and the laptop option in **Chat with models**
  use the native setup too. Start in ordinary **Chat** if you installed
  only Ollama.

```bash
JARVIS_AUTO_ROUTE=0 JARVIS_CHAT_MODEL=qwen3.5:4b .venv/bin/jarvis serve --open
```

### How many tokens can this computer use?

Open **Settings → Models and tools → Tokens**, pick an installed model and
choose **Check hardware**.
This reads local hardware and model metadata without loading the model,
sending a prompt or changing your settings. **Loaded window** shows the
runner's current allocation when available. **Estimated fresh load** uses
available memory now. A model already in memory can reduce that estimate.
Neither number guarantees a full-length prompt will finish.

When a recommendation is available, **Preview allocation** fills in the
form. Check the scope before choosing **Save allocation**. The native
setting covers both Qwen 4 profiles. The shared setting applies to all
models using that default. The reply budget is part of the total window.

## 5. Try agents and builds when ready

For temporary conversations use **Chat → Chat with models**. **One model**
uses native Qwen on the host. **All three** uses that model and two enrolled
PCs. **Shared model** is experimental and requires a separate private
launcher that the public release does not include. Pairing PCs alone will
not enable it. See [what each mode shares](USER_GUIDE.md#chat-with-models).

Select **Agents** in the sidebar. **Devices** shows the model, availability
and capabilities of each registered device. **Refresh** updates the roster.
The app checks for changes while this page is visible and idle. Choose a
ready device, use **Try an example**, read the recipient and select **Run task**.
The task box is separate from chat. No other computer is required for normal chat.

Choose **Open agent window** to see the task move between devices. Select
a finished step to read its reply. **Dock window** returns to the same task.
In **Laptop leads**, the laptop chooses a role for each selected device.
In **Parallel answers**, the laptop and each device start independently.
[Compare the results on synthetic tasks](AGENT_RESULTS.md).

Choose **Check JARVIS** to prepare an editable report of the most recent
task. The report includes timing and runtime facts. No model runs during
the preview. **Add code** opens a small text file into your draft and
resets the recipient to the laptop. Check for sensitive information yourself
before including a worker. Each chosen device sees the submitted text.

If a task times out, **Review on laptop** opens a new draft with excerpts
of completed replies. Edit it and select **Run task** when ready. Reconnecting
to the service never submits the task a second time. Restarting the service
clears in-memory task results. Save any answers you need first.

Use the clock selector beside the task mode to choose 1, 2, 5, 15 or
30 minutes, or 1, 2 or 4 hours. The limit includes the final review.
**Build here** and individual approvals have their own timers.
The default is 15 minutes for the whole task. At the limit JARVIS requests
cancellation. Check the device before retrying because it may still be finishing.

- **Laptop only** and multi-agent synthesis need the native Qwen 4 SC117
  profile. If you only installed Ollama, start in **Chat** instead.
- **Manage PCs** opens **Settings → Devices → Computers**. First use the
  [Linux worker kit](deploy/agents/README.md) on a trusted PC. JARVIS discovers
  up to eight registrations locally. It does not scan the network.
  Choose **Check** to verify the worker without sending a task. **Enable**
  verifies it again before making it available. **Pause** blocks new tasks.
  To retire a PC, follow the removal guide in the kit.
- **iPhone setup** opens **Settings → Devices → iPhone**. Follow the
  [phone guide](PHONE_AGENT.md) to load a compatible text model and start
  its local server manually in OnDevice. Keep the app open and the phone
  unlocked. Test a sample before authorizing the model. Authorization lasts
  up to an hour and ends if the JARVIS service restarts.
- A ready PC or phone can answer a separate task in **One remote agent**
  mode without loading the laptop model. Coding clients use a
  [restricted API](AGENT_CLIENT.md) and cannot approve actions or manage PCs.

**Save team** remembers the selection in this browser. Check the recipients
again each time you send.

For a first program, open **Agents → Build here** with a specific filename
and test in your request. Check every proposed write. **My builds** in
Chat or Agents shows the saved files. For a form that runs inside JARVIS,
choose **Build AI app** instead. The [app guide](AI_APPS.md) explains which
actions need a model and how to reopen a design.

### Optional outside review

In **Agents**, choose **Use subscription** to review the task with Codex
or exchange text manually with another assistant. **OpenAI API** is billed
separately. Both modes need the native laptop worker. Read the
[setup and sharing guide](SUBSCRIPTIONS.md) before sending a task.
For local work, leave the laptop in charge and select only trusted devices.

## 6. Keep control of your data

- Review each proposed action before approving it. To restrict chat tools,
  launch with `JARVIS_TOOL_POLICY=read-only`. This setting does not disable
  the separate import watcher. Sandbox commands require Bubblewrap,
  `prlimit` and Linux user namespace support. Leave commands disabled if
  the sandbox check fails.
- Before a large import, run `.venv/bin/jarvis backup --library` to make
  a verified backup of the database and retained originals. Keep the
  backup private. Back up workspace files and model assets separately.
- To try a separate device, follow [Pair an iPhone](PHONE_AGENT.md).
  Use a harmless sample first and check the recipients before sending
  a task. A review can share the draft as well as the question.

## If something goes wrong

| Symptom | Check |
| --- | --- |
| Browser asks for access | Use the private link from the current server terminal. |
| Port already in use | Check whether JARVIS is already running. For a different port, use `.venv/bin/jarvis serve --port 8766 --open`. |
| Model absent or unavailable | Run `.venv/bin/jarvis doctor` and `ollama list`. The diagnostic checks several optional models and can exit with status 1 even when your chosen model works. |
| No search result | Check the inbox path, import status and warnings. Try the text-only command above. |
| `no such module: fts5` | Use a Python installation linked to SQLite with FTS5 support and recreate the virtual environment. |

For a reproducible installation check, use a development environment with
pip, setuptools 75 or newer and the project dependencies already installed.
Run `.venv/bin/python scripts/verify_fresh_install.py` from the source tree.
The check builds an offline wheel in a temporary folder, starts a private
test server, imports one sample twice and checks search and a simulated
chat reply. It does not test model speed or hardware compatibility.
