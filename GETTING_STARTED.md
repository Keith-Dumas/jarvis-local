# Start using JARVIS Local 2.0

You can open your library and search imported text before choosing a model.
Add a local chat model when you want answers based on those records. A second
computer, phone and GPU are optional for this first run.

## 1. Install on Linux

Start in the folder containing `pyproject.toml`. Use your own Linux account
and a private directory outside any shared folder. You need Python 3.11 or
newer with `venv`, pip and SQLite with FTS5, plus a browser. The app uses
Linux file locks, Unix sockets and `/proc`. Native Windows is unsupported.
A Linux VM is an option to investigate on a Windows computer. Use the
browser inside the VM. GPU, USB and service integration in a VM or WSL
have not been verified.

Run these commands in a terminal. The install normally downloads Python
dependencies. Model weights are separate.

```bash
python3 --version
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/jarvis --version
```

Expect `2.0.1`. If Python cannot create the environment, install the
`venv` package matching your Python version through your Linux distribution.
Run later commands from the same project folder. In a new terminal, repeat
any environment settings you chose.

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
Check the folder shown in **Library → Imports** before you scan anything.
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

1. Save a plain text file containing “The garden contains silvermaple flowers”
   in the inbox. For this test use an empty inbox with only the sample file.
2. In **Library → Imports**, choose **Scan inbox now**. A manual scan checks
   the whole inbox, including when automatic watching is off.
3. In **Library → Search**, search for `silvermaple`. Open the hit and verify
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

In **Chat**, select the same installed model and start a new conversation.
Ask “What flowers does the garden contain in my imported file?” Check
the source behind the answer. Model quality and tool support vary.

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
  Qwen 4 profile. Regular Ollama chat works independently of that feature.

```bash
JARVIS_AUTO_ROUTE=0 JARVIS_CHAT_MODEL=qwen3.5:4b .venv/bin/jarvis serve --open
```

## 5. Choose an agent

Select **Agents** in the sidebar. **Devices** shows the model, availability
and capabilities of each registered device. **Refresh** updates the roster.
The app checks for changes while this page is visible and idle. Choose a
ready device, use **Try an example**, read the recipient and select **Run task**.
The task box is separate from chat. No other computer is required for normal chat.

- **Laptop only** and multi-agent synthesis need the native Qwen 4 SC117
  profile. If you only installed Ollama, start in **Chat** instead.
- **Manage PCs** opens **Settings → Computers**. First use the
  [Linux worker kit](deploy/agents/README.md) on a trusted PC. JARVIS discovers
  up to eight registrations locally. It does not scan the network.
  Choose **Check** to verify the worker without sending a task. **Enable**
  verifies it again before making it available. **Pause** blocks new tasks.
  To retire a PC, follow the removal guide in the kit.
- **iPhone setup** opens **Settings → iPhone**. Follow the
  [phone guide](PHONE_AGENT.md). Authorization lasts up to an hour and ends
  if the JARVIS service restarts.
- A ready PC or phone can answer a separate task in **One remote agent**
  mode without loading the laptop model. Coding clients use a
  [restricted API](AGENT_CLIENT.md) and cannot approve actions or manage PCs.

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
