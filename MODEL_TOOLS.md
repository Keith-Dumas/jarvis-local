# Model setup and tool reference

[Build AI apps or connect a standalone program](AI_APPS.md) with the one-shot `jarvis-ask` client. It reads a task on standard input and returns a JSON answer.

In JARVIS press **Ctrl K**, type **external models** and press Enter. Use
the selector to see setup steps for each route. **Models → Set up external
AI models** opens the same guide. Opening a guide never sends a prompt.

## Pick a model for this PC

Press **Ctrl K**, type **Recommend a model** and press Enter. You can also
open **Settings → Choose model**. Choose **Everyday use**, **Fast replies**
or **Coding**. The card shows the exact candidate, model type, suggested
quantization, approximate download size and a starting context.

- **Use in chat** selects an available model for the current chat. It preserves
  your draft. Loading happens when needed. Your Auto default stays the same.
- If the candidate is missing, review **Model details** and check disk space
  and licensing before running the displayed Ollama command yourself. Then
  choose **Check again**. A provider error means the list may be incomplete.
- **Check again** refreshes this Linux computer's local inventory and memory.
  Reviewing advice does not send hardware data to a ranking service, download
  weights, change token settings or start inference. Opening a model link
  visits the publisher. No information from your library enters the ranking.
- **Settings → Tokens** lets you check or adjust the actual limits. Starting
  context includes prompt, history and reply. A large saved reply budget can
  require a larger allocation or shorter history. For example, a 65,536-token
  reply cannot fit alongside the prompt in a 65,536-token window.

**Dense** models use the full network per token. **MoE** models route tokens to
selected experts. Loading still needs storage for all experts. A quantization
such as Q4_K_M or UD-IQ4_XS reduces weight storage to around four bits per
weight, with some tensors stored at other precisions. A short installed tag
can point to a different quant. Check the installed artifact before comparing.

The [offline shortlist](src/jarvis/model_advisor.py) was reviewed on
December 26, 2026. It favors compatible installed native Qwen profiles for
general work and coding, smaller weights for latency, and coding specialists
where memory permits. It reserves RAM for Linux and estimates weights and cache
separately from current free memory. It considers the first observed NVIDIA
GPU, falls back to a CPU estimate and never pools different PCs. It cannot
predict exact speed, guarantee a load or discover new releases on its own.
Recheck the date, tag, runner and workload before changing your default.

Catalog references include [Qwen3.5](https://ollama.com/library/qwen3.5/tags),
[Qwen3.8](https://ollama.com/library/qwen3.8/tags), [Qwen4](https://ollama.com/library/qwen4:35b-a3b-q4_K_M),
[Qwen3 Coder](https://ollama.com/library/qwen3-coder/tags),
[Coder Next](https://ollama.com/library/qwen3-coder-next:q4_K_M),
[stock native](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/tree/main/UD-IQ4_XS)
and [SC117 native](https://huggingface.co/SC117/Qwen4-35B-A3B-abliterated-UD-GGUF).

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

## Native Qwen 4

Use this for the **laptop coordinator**, **Laptop leads** or a local
Qwen 4 chat. Ordinary Ollama chat can skip this section. These steps are for
the SC117 community variant, labelled **Qwen 4 · Less restrictive**.
The Python installer does not include the runtime or the model. Read the
[model card and license](https://huggingface.co/SC117/Qwen4-35B-A3B-abliterated-UD-GGUF)
before choosing this 35B A3B model. This procedure does not change the
default model, launch inference or start a service.

### 1. Prepare the Linux runner

Use the normal Linux account that runs JARVIS. Work from the extracted
project directory after running [the installer](GETTING_STARTED.md#1-install-on-linux).
Plan for 32.04 GB of model files plus runtime space. The native GPU path
targets NVIDIA CUDA device 0. JARVIS checks available memory before loading.
Check `nvidia-smi` for the driver and free GPU memory.

Get a trusted Linux build of [llama.cpp](https://github.com/ggml-org/llama.cpp/releases/tag/b12977)
that supports this Qwen 4 model, Unix sockets and the flags in
[`server_args`](src/jarvis/qwen4.py). The tested runtime was b12977. Choose
the build for your architecture and driver, verify it against the publisher's
checksums and extract it privately. Keep the matching libraries with the
executable. The JARVIS script checks that the file is executable, and you
must check its origin and compatibility separately.

The following commands use the default location. If JARVIS already has a
working runner, skip the link command. Otherwise replace the example path
with the **absolute directory containing `llama-server`**. The link command
refuses to replace an existing runtime.

```sh
root="${JARVIS_QWEN4_HOME:-$HOME/.local/share/jarvis-qwen4}"
mkdir -p -m 700 "$root"
ln -sT -- /absolute/path/to/extracted/runner-directory "$root/runtime"
"$root/runtime/llama-server" --version
```

Stop if the version check fails. Resolve missing CUDA or other libraries
using the runtime's instructions. If using a custom `JARVIS_QWEN4_HOME`,
use the same absolute path for the installer and the JARVIS service.

### 2. Install the weights

Choose **one** method. Online downloads use `curl` over HTTPS and contact
Hugging Face and its file hosts. JARVIS pins a specific revision, checks
the file lengths and SHA-256 digests, then publishes the complete model
directory without replacing an existing one.

- **New machine** — Fetch both files. If a matching stock second shard
  exists, the installer reuses it locally.

  ```sh
  .venv/bin/python -IB scripts/install_qwen4_abliterated.py --standalone
  ```

- **Existing stock installation** — Allow only the first shard to download
  (20.52 GB). The installer needs the shared second shard locally. It uses
  a filesystem clone or a hard link, so keep both copies read-only in use.

  ```sh
  .venv/bin/python -IB scripts/install_qwen4_abliterated.py
  ```

- **Offline** — On another machine obtain both exact files from the
  [pinned UD-IQ4_XS revision](https://huggingface.co/SC117/Qwen4-35B-A3B-abliterated-UD-GGUF/tree/4506910f25535c114bb2139213518677e6c1335e/UD-IQ4_XS).
  Create the private folder below, then transfer just the two GGUF files
  there, preserving their names. Their filenames end in `00001-of-00002.gguf`
  and `00002-of-00002.gguf`.

  ```sh
  root="${JARVIS_QWEN4_HOME:-$HOME/.local/share/jarvis-qwen4}"
  mkdir -p -m 700 "$root/models/.qwen4-abliterated-install"
  ```

  After the transfer, run the local verification and installation command.
  It also verifies a completed installation without downloading anything.

  ```sh
  .venv/bin/python -IB scripts/install_qwen4_abliterated.py --offline
  ```

For an interrupted transfer, repeat the same command to resume. If a
checksum fails, keep the reported file aside and obtain a verified copy.
Do not create a verification receipt yourself. A conflicting model folder
is preserved so you can inspect it before retrying.

### 3. Choose the model in JARVIS

1. Open **Settings → Models → Refresh availability**. Find **Qwen 4 ·
   Less restrictive**. If absent, confirm the service uses the same account
   and model path, then run the offline verification above.
2. To try it in one conversation, choose that profile in **Chat**. To use
   it for the laptop by default, choose it under **Default for Auto** and
   select **Save default**. Check **Settings → Tokens → Check hardware**
   before raising the context or reply limits.
3. Choose **Load** or send a short test question. Confirm a complete
   answer and use **Unload** when idle. If loading fails, check the runtime
   and memory readings before trying a smaller window.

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

Use **Agents → PC roles → Add PC** on your local network. [Pair the PC](ADD_PC.md)
once and verify the model before sharing text. Choose **One remote agent**
and send a fictional test with workspace actions off. Use **Pause** to block
new tasks. If your paired PC is reserved for Compute, choose **Load AI** and
confirm in place. [Manual workers](deploy/agents/README.md) and
[Compute permissions](COMPUTE.md#enroll-a-pc) have separate setup guides.

## iPhone

Get a local answer inside OnDevice first. Start **Studio home → Local API
Server** and keep the app open. In **Settings → iPhone**, choose the
transport and check the server. Verify the entire TLS public-key pin on
both screens before revealing the phone key. Choose **Connect**, choose
the loaded model, and run a sample. A successful test allows a separate
one-hour authorization in Agents. See the [phone guide](PHONE_AGENT.md)
for USB, disconnection, pin changes and manual tests.

## Ask for an action

- Type `/tools` in Chat for the available tools, exact workspace and approval
  requirements. Project and read-only policies change this list.
- For a small program, ask “Create a Python script called total.py that
  prints the sum of 1 through 5. Run it and verify the output.” A follow-up
  such as “Change it to sum through 6 and test it” can use the last build.
- To request a workspace build explicitly, start with `/build`. A focused
  coding turn can use `list_files`, `read_file`, `write_file` and
  `run_command`. Include a documentation link in your own request to make
  `read_page` available. Personal archive retrieval is skipped. JARVIS can ask for
  a missing step, fold repeated reads and use failed checks to guide repairs
  within the turn limit. A new write invalidates earlier checks.
- Try “Build a small original Rust terminal game with adjacent block mining,
  placement and movement using the standard library.” With the
  [optional compiler](deploy/RUST_CHECK.md), approve the source write, then
  the check such as `rustc game/main.rs`. The Rust-only path compiles and
  links in isolation. Cargo, downloaded packages, playing the game and keeping
  the binary are outside this check. A successful compile cannot verify gameplay.
- Use **Agents → Build here** or [Build from review](AI_APPS.md#build-a-first-program)
  to build with the laptop model inside Agents. A worker's text or proposal
  cannot execute an action. Writes and sandbox checks need separate approvals.
- Find the saved source under **Agents → My builds** or type `/builds` in
  Chat. **Find saved files** on a completed reply brings matching files to
  the top. Search for `AI app` to reopen a saved form. For a preview you
  closed before saving, try [Restore design](AI_APPS.md#save-or-recover-a-design)
  in the same tab.
- Check the badge for **Script**, **Test runner** or **Compile check**.
  It applies only to the matching file contents. Read the output to verify
  which tests ran and whether the program produced the expected result.
- To change JARVIS itself visually, use the **Appearance** shortcut or type
  `/appearance` in Chat and choose **Open appearance**. Preview a theme,
  accent, spacing or text size. **Apply changes** saves in this browser.
  **Undo** restores the previous look. Creating a workspace prototype does
  not patch the installed application.

## Use a Web or LAN page

Each approval covers one read from the laptop. Read-only mode disables
page reads. Choose the route based on who should see the text.

**To let your chat model read a page**, choose **Chat → Web / LAN**, paste
the URL and choose **Add to message**. This edits the draft. Send it, then
check the exact address when JARVIS asks. Choose **Allow this action** or
**Deny**. You can also type “Use read_page on https://example.org/ and
summarize it.” Up to three distinct eligible links from this message can
be requested, each with its own approval. The page excerpt goes to the
selected model for this turn. Your message and the model’s reply stay in
local history, including any text the model quotes.

**Agents → Build here** can use documentation when you include the URL in
your own task. Try “Use read_page on https://docs.python.org/3/library/csv.html
and build a small Python CSV reader. Include a headless self-test and run it.”
Review the page read, file write and test separately. The test sandbox stays
offline. A Python syntax check alone cannot establish how the program behaves.

**To choose what the agents see**, use **Agents → Web / LAN**.

1. Paste the URL and choose **Review address**. That check stays local.
   **Allow once** contacts the server and opens a preview for you.
2. Highlight a passage and choose **Add selection**, or choose **Add to
   task** for the whole preview. Both include the URL. Choose **Cancel**
   to leave the task unchanged.
3. Check the draft and recipients before **Run task**. It starts on
   **Laptop only** with workspace actions off. Other workers you select
   will receive the quoted text and address. For a coding session, clear
   the editor and type your own **Build here** request with the link.

**If the address is rejected**, copy the final page URL after any redirects.
Use public HTTPS or a private IPv4 address on your LAN. LAN pages support
HTTP on port 80 and HTTPS on port 443. HTTP is unencrypted. Remove any
fragment, sign-in details or tokens. LAN addresses cannot include a query.
Public pages support a few documentation options such as `?lang=en`.

The server sees the requesting IP and address. JARVIS sends no cookies,
follows no redirects and runs no page scripts. Use short UTF-8 text, HTML,
Markdown or JSON pages. The reader accepts up to 1 MiB and returns up to
5,000 characters of page content. Treat that text as untrusted and check
it against the source before acting on it.

## Personal chat tool sheet

**Chat → Inbox** lets you choose a text excerpt before asking a question.
For a model-directed text search use `inbox_search` with a short `query`,
optional `platform` (`all`, `chatgpt`, `instagram` or `github`) and
`owner_only` for attributed messages. It searches indexed Inbox receipts.
The first page is 0. When a result has `has_more`, keep the topic and
filters unchanged and increment `page` by one to see eight more excerpts.
The highest page is 9. Stop when the evidence answers the question.
Treat `partial_match` as a topic to verify. A limited search cannot prove
that a message was never sent. Use `inbox_manifest` to locate original
files and `search_knowledge` for the broader library. Project chats keep
their own scope.

**My builds → Search code** looks up definitions and imports in supported
Python, Rust, JavaScript and TypeScript files. The `code_map` tool accepts
a workspace-relative `path` and optional `query`. It reads up to 96 files
and 2 MiB in total, with 128 KiB per file, returning up to eight results.
It can miss symbols, generated files and unusual syntax. Read the current
file before proposing an edit. Neither new tool is available to remote
agent proposals.

Open **Tools** to see the live catalog, real input names, paths and examples.
Search by name or purpose. Filters show reads, actions needing consent and
tools usable in project chats. Under read-only policy, approval tools are
absent. The desktop app with an inbox lists 30 tools, or 22 in read-only mode.
The standalone CLI has 26 with an inbox. The four Security Center reports
require the running app. Project chats allow up to 12 tools, or eight in read-only mode.

Choose a category and open a card. **Try in chat** inserts an editable example.
Replace the sample filenames and check the chat before sending it. When you
know which read you want, starting with **Use** and the exact function name
can help Qwen select it. For example, try **Use runtime_resources to report
available RAM and VRAM**.

| Tool | Approval | Project chat | Example request |
| --- | --- | --- | --- |
| `current_time` | No | Yes | Use current_time to read the local clock. |
| `read_page` | Yes | Yes | Use read_page on https://example.org/ and summarize it. |
| `frame_prompt` | No | Yes | Rewrite my idea as a video prompt for Frame Studio. A sailboat crosses a misty lake at dawn. |
| `list_files` | No | Yes | List my workspace files. |
| `code_map` | No | Yes | Find the definition of main in my workspace with file and line numbers. |
| `read_file` | No | Yes | Read notes.txt and summarize it. |
| `workspace_checksum` | No | Yes | Use workspace_checksum to check the SHA-256 of sample.txt. |
| `workspace_compare` | No | Yes | Use workspace_compare to compare sample.txt and second.txt. |
| `runtime_resources` | No | No | Use runtime_resources to show available RAM and VRAM. |
| `library_status` | No | No | Use library_status for import and memory counts. |
| `security_host` | No | No | Use security_host to explain any host health flags. |
| `security_network` | No | No | Use security_network to show my main link and packet drops. |
| `security_devices` | No | No | Use security_devices to summarize my saved router list and recent manual checks. |
| `security_alerts` | No | No | Use security_alerts to summarize recent SSH outcomes and current warnings. |
| `search_knowledge` | No | Yes | Find Fernlight Bridge and cite its source. |
| `remember` | Yes | Yes | Remember my preference for metric units. |
| `write_file` | Yes | Yes | Create outline.txt with the agreed headings. |
| `run_command` | Yes | Yes | Run pwd inside the disposable workspace. |
| `inbox_list` | No | No | Show my top-level inbox entries. |
| `inbox_search` | No | No | Use inbox_search to find my own ChatGPT messages about Fernlight Bridge. |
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

## Draft a Frame Studio prompt in Chat

Open **Tools → Frame Studio → Draft an image or video prompt → Try in chat**.
Replace the sample scene with your idea and send when ready. A tool-capable
model can call `frame_prompt` with up to 1,200 characters of scene description.
It returns a prompt, a negative prompt where supported and a short guide.

| Goal | Mode | Compatible models |
| --- | --- | --- |
| Create a still | `image` | `anima`, `klein`, `lightning`, `zimage`, `qwen21` |
| Edit a photo | `photo` | `anima`, `klein`, `lightning`, `zimage`, `qwen21` |
| Describe a new animation | `video` | `wan22`, `wan21`, `wan14`, `wan14fast` |
| Restyle a clip | `remix` | `wan22`, `wan21`, `wan14`, `wan14fast` |

Use `klein` for targeted photo edits and `zimage` for restyling with a
strength control. [Qwen Image 2.1](https://huggingface.co/Qwen/Qwen-Image-2.1/blob/main/LICENSE)
is for research or evaluation. `wan22` selects Wan 2.2 5B. `wan14` selects
the full A14B workflow. `wan14fast` uses LightX2V with a four-step schedule
and no negative prompt. For a remix, it uses one to four of those steps
according to strength. A strength of 100% can replace the original scene.

For example, try “Draft a Frame Studio video prompt with wan14fast for a
paper boat moving across a moonlit pond.” Pick **Prompt Studio** to send a
reviewable draft to the local editor. The render models are separate from
the chat model and must be installed in Frame Studio.

The tool composes text locally. It never opens your media, downloads weights,
saves a file or starts a render. Copy the draft into Frame Studio to review
it before rendering. Your idea and results can appear in the local chat
history. The tool audit omits the scene and generated text. As with other
chat requests, the selected chat provider receives the conversation.

## What the new reports can establish

- **File checks** stream regular workspace files up to 256 MiB each with
  a four-second shared deadline. Use `expected_sha256` with a digest obtained
  from a trusted source to verify a download. A match compares bytes, without
  deciding whether a file is safe. A mismatch is a successful measurement
  with `matches: false` or `identical: false`. No file contents are returned.
- **Runtime and library** return measurements and counts. A missing sensor is
  unknown. The indexed record count includes metadata. The library report
  reads one database snapshot without walking the inbox or training a model.
- **Security reports** return bounded observations for local personal chat.
  The device summary counts saved router entries and eligible PC checks under
  five minutes old. Start a manual check in **Security → Devices** to update it.
  The reports omit names, addresses, journal text and sign-in tags. Tool results
  can appear in your local conversation history. Only the operator can use the
  separate confirmation controls in [Security Center](SECURITY_CENTER.md).
- **Tests** use `PYTHONPATH=src:tests .venv/bin/python -m unittest test_tool_catalog_matrix test_report_turns test_workspace_integrity`.
  On an idle system, `PYTHONPATH=src .venv/bin/python scripts/verify_native_tools.py --run`
  tests Qwen 4 with synthetic requests. This takes the model slot and releases
  any idle chat runner. It checks generated calls without running them.

### Local Qwen check on December 19, 2026

The Qwen 4 35B profile generated the expected call and exact arguments for
**26 of 26** named prompts and **8 of 8** plain-language prompts. Earlier
tests exposed two different ways an explicit request could go wrong. The
model could select a different tool or add optional values, such as a larger
file listing. JARVIS now sends only the requested schema with an instruction
to omit unspecified options for that round. The next round gets its normal
permitted tools. Only a permitted read can be pinned by the chat shortcut.

These are single-turn tests with synthetic names and a short system prompt.
No generated actions ran in this test. Separate integration tests exercised
the executors in disposable workspaces, including approval and denial paths.
Real chats can have additional context. Check the proposed arguments before
approving changes.

The file checker follows the confined-directory and read-only design in the
[MCP filesystem reference](https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem).
[Wazuh](https://github.com/wazuh/wazuh) and [osquery](https://github.com/osquery/osquery)
informed the distinction between an integrity reading and an incident, and the use
of structured system reports. JARVIS uses its own local readers and needs none of
these projects installed.
