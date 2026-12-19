# Model setup and tool reference

In JARVIS press **Ctrl K**, type **external models** and press Enter. Use
the selector to see setup steps for each route. **Models → Set up external
AI models** opens the same guide. Opening a guide never sends a prompt.

## Choose where work happens

| Your goal | Start here | What leaves the laptop |
| --- | --- | --- |
| Ask questions about your library | [Ollama or a supported native Qwen profile](#local-chat) | Nothing for local inference with downloaded weights on loopback. Downloads contact the provider. |
| Use a model file you already have | [Import a compatible GGUF](#bring-your-own-gguf) | No upload is needed for a local file. |
| Use a ChatGPT account for planning and review | [Codex](#codex-with-chatgpt) | Selected task and usable draft excerpts go to Codex. |
| Review work with Claude, ChatGPT or another app | [Manual transfer](#manual-transfer) | You choose what to paste into the other app. |
| Make paid API calls | [OpenAI API](#openai-api) | The selected task and draft excerpts go to OpenAI after confirmation. |
| Run a separate model on a PC | [PC worker](#another-pc) | The assigned task, role and any draft sent for review. |
| Use a model running on your phone | [OnDevice](#iphone) | The selected task and any draft you ask the phone to review. |

**Chat** can use local records, approved memories and permitted tools.
**Agents** starts with a separate task. External leads do not get your
library, chat history, shell or personal tool catalog automatically. Review
every prompt, attached snippet and draft before sharing it. A compatible
model in another app is not automatically a JARVIS chat provider. There is
no general-purpose third-party API URL field.

## Local chat

1. Install [Ollama for Linux](https://docs.ollama.com/linux). Keep the
   server on this PC at `http://127.0.0.1:11434`. Run `ollama list`.
   If the server is stopped, run `ollama serve` in a separate terminal.
2. Pick a downloaded, local text model. For a small example, review the
   [Qwen3.5 4B model](https://ollama.com/library/qwen3.5:4b) and its license.
   The pull below uses storage and network bandwidth. Skip it if installed.
3. Run the following in a terminal on the host. Exit the sample with `/bye`.

```sh
ollama pull qwen3.5:4b
ollama run qwen3.5:4b "Reply with the word ready."
ollama list
```

4. Open **Models → Refresh availability**. In **Chat**, select the
   installed name under the message field. Use **Tokens → Check hardware**
   to inspect the estimated capacity. Keep your first message short.
5. Ask **Use current_time to tell me the local time**. Look for a successful
   call in **Activity → Tool audit**. A plausible answer alone is insufficient.
   [Tool calling](https://docs.ollama.com/capabilities/tool-calling) varies
   by model and template. A model can generate text while failing this test.

If you set `JARVIS_OLLAMA_URL`, use a direct HTTP or HTTPS server address.
A path prefix is allowed. Credentials, query strings and fragments in the URL
are rejected. The chat and embedding client skips environment proxies and
redirects. Keep the default loopback address for private local inference.
A different host receives any prompts or embedding inputs sent to it.

**Refresh availability** forces a new inventory and GPU check. A successful
screen refresh does not load a model. Sending a message rechecks the selected
model and its resource requirements. See [model measurements](MODEL_PERFORMANCE.md)
for how to read the reuse counter.

Use **Chat** with Ollama even if the laptop agent says unavailable. The
laptop coordinator depends on the separate native Qwen 4 SC117 profile,
its matching runner and verified model assets. An Ollama alias cannot
satisfy that requirement. Choose a ready PC or phone in **One remote
agent** if you only need that device. Embedding models support retrieval
and are separate from chat models.

## Bring your own GGUF

Use weights you trust and have rights to run. Check that your installed
Ollama supports the architecture and template. A file extension alone
does not establish compatibility. Keep weights outside the inbox, workspace
and Git repository. In the model folder, create a new plain text file
named `Modelfile` containing the following line. Replace the filename.

```text
FROM ./model.gguf
```

Choose a fresh model name and run the commands in that folder.

```sh
ollama create my-chat -f Modelfile
ollama run my-chat "Reply with the word ready."
ollama list
```

Then refresh Models and select the exact name in Chat. If import fails,
check the [Ollama import guide](https://docs.ollama.com/import) for
compatible formats and split files. Test the base model before adding any
adapter. Importing weights does not train them.

## Codex with ChatGPT

1. Verify that **Agents → Laptop only** can finish a short example.
   Install a native Linux Codex CLI and Bubblewrap with `--ro-bind-fd`
   support. Run `codex login` and finish [ChatGPT sign-in](https://developers.openai.com/codex/auth/).
   Check the same Linux account with `codex login status`.
2. Open **Agents → Open agent window → Use subscription**. Choose
   **Codex · ChatGPT sign-in → Check again**. This integration checks an
   eligible personal Plus or Pro plan and included usage. A subscription
   by itself does not guarantee that the local readiness check will pass.
3. Choose the workers. Use **Review task**, then **Send to Codex** only
   after checking recipients. Codex can plan roles and review drafts.
   JARVIS stops if included usage cannot be confirmed or credits might be
   charged. It never silently starts a billed API task.

## Manual transfer

Choose **Use subscription** in the agent window. Select a copy-and-paste
option. Under **Review task**, use **Copy request**. Paste into the other
assistant. Within 15 minutes paste only the requested role letters, one
per worker in the displayed order. Choose **Run workers**, inspect their
answers and use **Copy drafts**. Paste the review into **Final answer**
and choose **Use this answer** before restarting or starting a new task.
Keep the other app's credentials in that app.

## OpenAI API

API usage is [billed separately from ChatGPT](https://help.openai.com/en/articles/8156019).
Start with a small task and check your project's usage controls. In the
agent window choose **OpenAI API** and an offered model your account can
access. Obtain your own key from the [API keys page](https://platform.openai.com/api-keys).
Enter it only in **OpenAI API key**, then choose **Connect for 1 hour**.
Use **Review & send** to inspect destinations, then **Send to OpenAI** to
authorize up to two calls. **Forget key** ends the session early. Closing
the browser tab leaves it active until expiry or service restart.
Never put keys into a task, screenshot, guide or shell history.

## Another PC

Use the [worker kit](deploy/agents/README.md) for a Linux machine you
control. Choose the CPU profile or the NVIDIA profile, prepare the
compatible model and runtime on that PC, and verify the SSH host key.
The hub needs a separate expiring registration. Use **Agents → Manage PCs
→ Check**, then **Enable**. Choose **One remote agent** and send a
fictional test with workspace actions off. Disable access with **Pause**.
If the device is reserved for dedicated Compute work, return it to shared
use first. [Compute enrollment](COMPUTE.md#enroll-a-pc) is independent.

## iPhone

Get a local answer inside OnDevice first. Start **Studio home → Local API
Server** and keep the app open. In **Settings → iPhone**, choose the
transport and check the server. Verify the entire TLS public-key pin on
both screens before revealing the phone key. Choose **Connect**, choose
the loaded model, and run a sample. A successful test allows a separate
one-hour authorization in Agents. See the [phone guide](PHONE_AGENT.md)
for USB, disconnection, pin changes and manual tests.

## Personal chat tool sheet

Open **Tools** to see the live catalog, real input names, paths and examples.
Search by name or purpose. Filters show reads, actions needing consent and
tools usable in project chats. Under read-only policy, approval tools are
absent. A configured inbox enables the full set of 18. Tools follow the
selected chat's permissions even if a model suggests otherwise.

| Tool | Approval | Project chat | Example request |
| --- | --- | --- | --- |
| `current_time` | No | Yes | Use current_time to read the local clock. |
| `list_files` | No | Yes | List my workspace files. |
| `read_file` | No | Yes | Read notes.txt and summarize it. |
| `search_knowledge` | No | Yes | Find Fernlight Bridge and cite its source. |
| `remember` | Yes | Yes | Remember my preference for metric units. |
| `write_file` | Yes | Yes | Create outline.txt with the agreed headings. |
| `run_command` | Yes | Yes | Run pwd inside the disposable workspace. |
| `inbox_list` | No | No | Show my top-level inbox entries. |
| `inbox_manifest` | No | No | Find indexed exports in the manifest. |
| `inbox_preview` | No | No | Preview example.zip and suggest a location. |
| `inbox_archive_coverage` | No | No | Check what was indexed from example.zip. |
| `inbox_instagram_senders` | No | No | Count imported messages with confirmed senders. |
| `inbox_history` | No | No | List previous moves and IDs. |
| `inbox_move` | Yes | No | Preview example.zip and ask before moving it. |
| `inbox_ingest` | Yes | No | Preview example.zip and ask before indexing it. |
| `inbox_undo` | Yes | No | Review the move ID before restoring the file. |
| `learning_qwen4_status` | No | No | Check reviewed counts and whether one prompt and reply occur on both sides of the evaluation split. A true `split_overlap` blocks a new trial. |
| `learning_prepare_qwen4` | Yes | No | Prepare the exact reviewed dataset after checking its digest. |

- Review the complete path and arguments before allowing an action. Inbox
  moves and ingestion require the exact preview digest. Preparation saves
  reviewed examples locally. It does not start training.
- Project search follows linked evidence. Approved facts and workspace
  access remain shared. Commands run in an isolated disposable copy with
  no network. File edits made by a command are discarded.
- With eligible **local PC agent** tasks, explicitly enabled workspace
  proposals can request only a permitted subset of `list_files`,
  `read_file` and `write_file`. Each proposed action requires separate
  local review. External-led sessions cannot run these tools.
- If a task fails, check each worker's result and **Activity → Tool audit**.
  An empty audit can mean the model returned text without invoking a tool.
  A missing control can mean the current policy, project scope or provider
  does not allow it. [Review agent prerequisites](SUBSCRIPTIONS.md).
