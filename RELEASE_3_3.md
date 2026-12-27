# JARVIS Local 3.3.1 · Linux edition

## Ubuntu package revision 6

- A matching local Qwen process already holding a GPU model can reuse its
  allocation when memory is tight. Cold starts and larger context windows
  still need the full memory check.
- Build distinguishes a program’s own self-test from an independent check
  and asks for tests of intermediate states and failure cases.
- Learning can train once on selected, approved owner replies from ChatGPT
  and Instagram and compare the candidate with the base on fictional tasks.
  Changing the active model still requires an explicit choice. Training
  requires the separate local lab described in [Training](TRAINING.md).
- [Distributed inference results](DISTRIBUTED_INFERENCE.md) describe the
  tradeoffs of a second opinion and splitting a model across machines.

The Linux test run passed 3,128 distinct automated tests, including ten
cases repeated with optional tools. All 97 Chromium suites passed across
runs. The appearance test originally used the real RAM check with a fake
chat response and failed under heavy memory pressure. It passed unchanged
after the VM closed. With the memory reading fixed inside the mock, all
97 suites passed together. The application retains its memory checks.

App Center installed revision 6 on a fresh Ubuntu Desktop 26.04.1 VM.
For an upgrade from revision 4, App Center showed “Installed” early.
[Software Install](DESKTOP_INSTALL.md#update-a-desktop-installation)
completed the upgrade. A search returned the same sample record once.

## Ubuntu package revision 5

- **Home → My PCs → Live hardware** shows processor load, available GPU
  readings and drive activity. A separate monitoring key can outlast job
  permission. See [read-only monitoring](COMPUTE.md#keep-monitoring-an-always-on-pc).
- The public multi-PC examples and guest requests agree on worker names.
  Personal workstation labels are unnecessary.
- Reasoning preferences follow the active tab. A hidden tab skips a queued
  preference request and refreshes when you return.
- Voice setup explains which features require a separately provisioned
  private gateway. No phone service or private pairing is installed by this package.
- Windows testing is separate. See [the compatibility checklist](WINDOWS_READINESS.md).

The revision 5 source passed 3,114 distinct automated tests including ten
rerun with the optional local tools. All 97 Chromium suites passed with
the corrected release files. The unpacked package passed a synthetic
import, a repeat scan, search, authenticated web access and mock chat.
A later graphical test installed revision 5 in an offline Ubuntu 26.04.1
live VM. The sample note was imported and found without a model. See
the GitHub release for results on the final installer.

## Changes since 3.3.0

- [Desktop setup](DESKTOP_INSTALL.md) adds a graphical installer for Ubuntu 26.04 amd64, an optional local model download, progress, cancellation and retry. The source ZIP is for development.
- **Build here** accepts supported local starters when the native model is missing. A simple request such as “verify it prints 55” can fail even if the script exits successfully. The app can request a corrected revision with fresh approvals.
- **Add PC** offers file pickers, address and SSH checks, pairing recovery and cancellation. An active helper still needs explicit removal.
- Owner-only searches keep other participants out of the conversation roster. Exact conversation names survive crowded shortlists.
- The Ubuntu desktop package includes an Ollama CPU engine. GPU runtimes, models, image generation and other optional services are separate. This is a single-user prototype.
- On a PC with several eligible starter models, automatic Chat and Build selection now prefer the most capable size that fits after any configured choice. Both keep the installed spelling. Duplicate or remote starter entries are excluded.
- Chat deletion waits briefly for the inbox scanner to finish and continues to protect an active writer. Busy servers can reuse local connections and monitor shared workers even with more than 1,024 open file descriptors.
- Arithmetic questions with a short answer format stay out of automatic web search. Public factual questions can still go online. Turn off **Auto web** for an offline chat.
- For a new Python file with an exact output goal, the model proposes a write. After saving, JARVIS proposes the matching test. Inspect each approval. An unrelated command or path cannot replace that test.

## Previous verification for revision 4

The Linux candidate passed 3,020 distinct offline tests and 94 browser suites.
We installed the package through the GUI inside an Ubuntu Desktop VM, downloaded
a Qwen3.5 2B starter and upgraded to package revision 4. After a reboot with the
VM offline, JARVIS started at sign-in. **Build here** saved a Python script,
requested separate approval to test it, verified the sum of 1 through 10 was 55
and listed the script under **My builds**. The small model made mistakes on
earlier attempts. Check generated code and test the result before relying on it.

This pass did not retest live remote PCs or Windows. The installer is unsigned.
See [Desktop installation](DESKTOP_INSTALL.md) and [Testing](TESTING.md).

## Original Linux release

A single-user Linux workspace for searchable archives, local chat and software projects.
Start with the [installation guide](GETTING_STARTED.md) or [find a feature](UNIFIED.md).
A fresh install includes the source, installer, documentation and a fictional demo.
Models, archives, credentials, generated projects and optional service installations stay separate.

## What changed

- **[Add PC](ADD_PC.md)** runs a trusted setup ZIP with one command. Resume
  unfinished kits first, compare the two keys and connect. For documents,
  check the displayed IP before approving. Access remains limited to the
  selected job.
- **Personal chat** recovers after an interrupted refresh. Stop releases
  the editor, repeated real messages survive reopening and a failed
  search no longer mixes older results into a new query.
- **Library** records import recovery information before staging. **My builds**
  keeps space for older saved apps. Approved edits preserve owner execution
  on executable files.
- **Shared model** waits for the worker to restore the previous role.
  Existing login services need the [upgrade step](#upgrading-automatic-startup).

[Reproduce the failure cases](TESTING.md#make-the-difficult-failures-repeatable)
or read the [Windows readiness plan](WINDOWS_READINESS.md). Windows remains untested.

- **Home → Choose model** opens the hardware recommendation. It is also
  available in a chat with no model, from **Ctrl K** or in **Settings → Choose model**.
  Compare everyday, fast and coding choices with an exact quant, file size,
  starting context and availability. [How the estimate works](MODEL_TOOLS.md#pick-a-model-for-this-pc).
- **Ctrl K** understands phrases such as “write code”, “search messages”,
  “turn off AI” and “web search”. Opening a shortcut does not send a draft.
  On a short desktop screen the tools list scrolls separately from Lock and chat search.
- **Model Chat** keeps unsent text if a PC disconnects. Refresh the original
  PCs or confirm moving the draft to one model. Nothing resends automatically.
  Failed checks stay visible when you reopen **My PCs** in the same session.
- Switching screens during a model start or stop keeps the progress visible.
  Reviewing shared inference settings preserves the saved native reply limit.
  The native installer supports explicit standalone downloads and offline reuse.
- **New chat** sits beside the title of a saved conversation. Start with a
  blank message and recover an unsent draft in its original thread.
  Clearing Find a chat or starting a new chat clears a title filter. An older
  chat opened outside the current page stays visible until its page loads.
  **View all** opens the conversation list on phones. Late responses leave
  newer chats and menus alone. Search matches stay separate from citations.
- Library search shows indexing progress after a file upload or scan. It updates
  the first-run view and prompts you to search again when new records arrive.
  The query is never repeated automatically.
- Fresh installs include both helpers for optional remote Python checks.
  The owner must still enable the feature and approve each transfer.
- **Load**, **Cancel** and **Unload** follow the owner around the app. The
  app checks model state before a click takes effect. A late cancellation
  cannot unload a model that has already finished starting.
- **PC roles** keeps the current task open. Switch an authorized worker
  between AI and Compute, or stop a managed model while independent server
  services continue. A role change never starts a Compute job.
- [Add PC](ADD_PC.md) prepares separate expiring kits for a model, a document
  checker or a compression test. If a download is interrupted, **Get kit again**
  restores the same identity and deadline. [Advanced permissions](COMPUTE.md#switch-a-dedicated-pc)
  remain separate.
- Home separates saved **Personal chat** from temporary **Model Chat**. **Search library** works with the model unloaded. **My builds** sits beside the shortcuts.
- **Settings** puts models, tokens, devices and appearance in the first row. **Ctrl + K** searches across the app. Closing search on a phone returns keyboard focus to the menu.
- **Agents** distinguishes creating files from asking for an answer. **Ctrl / ⌘ + Shift + Enter** opens a build preview. File changes still need approval. The live agent window now releases focus when a saved mod or scene opens.
- Saved replies show bold text and code without treating model output as executable HTML. The raw reply remains available for export. Short landscape screens have more room for the transcript.
- Auto web keeps questions about notes, notebooks, transcripts and meeting minutes local by default. Release and patch notes can still use public search. Review the outgoing preview before sending. Turn off **Auto web** for sensitive conversations.
- The Linux installer checks the SQLite features the app uses before creating a virtual environment. A failed background status check disables the import control until a successful refresh.

## Previous verification for 3.3.0

The release test used a separate copy of the public source with disposable
home directories and fictional conversations. The five test groups reported 2,949
executions. Of these, 2,940 passed directly. All nine skipped cases passed
with the installed tools in a separate 52-test run. The groups overlap.

- The new regression checks caught the failures on the earlier build. All
  seven checks also cleared on the updated Linux installation.
- All 93 Chromium browser suites passed against an unchanged source snapshot.
  The installer checks launched three roles in private temporary directories.
- The saved-chat journey passed in Chromium, Firefox and WebKit at five
  viewport sizes. These are browser layouts on Linux.
- A fresh wheel passed authenticated startup, two scans, import, text search
  and simulated chat. The mod workshop used a local Java compiler. Two
  example recipes passed checks for ingredient order, output and invalid input.
- A synthetic worker that took 52 seconds to clean up returned from Compute
  to AI. The import tests used a 2,500-message synthetic archive. The pairing
  tests used temporary identities and a simulated final handshake.
  These fixtures cannot certify a specific network or hardware configuration.

The following table records earlier performance measurements. Timing varies
with the host and workload. See [how to rerun the checks](TESTING.md).

## Measured results

The following measurements describe 3.3.0.

Tested with Python 3.14 and Chromium on an x86-64 Linux host.
Separate hardware checks used a GPU worker and a CPU server on a private network. Results depend on the host and workload.

| Check | Result | Scope |
| --- | --- | --- |
| Repeat login page | 74.52 to 28.62 ms median, about 62% lower | 15 paired warm visits per configuration using the same interface |
| Static requests per repeat visit | 55 to 1 median | Only matching versioned CSS and JavaScript are reusable |
| Message area at 568 × 320 | 28 to 89 pixels high | Browser viewport with a synthetic conversation |
| Message area at 844 × 390 | 28 to 151 pixels high | Same fixture |
| Qwen tool selection | 30/30 named, 9/9 plain-language examples | Generated calls were validated without execution. Two invalid test inputs were corrected and rerun. |
| Persistence smoke test | 80 cycles, 5 test server restarts | 476 seconds with fictional documents, a simulated provider and blocked external connections |

The earlier 3.3.0 candidate passed **2,934 core tests** and **90 Chromium
browser suites**. The table above describes the initial build. The two
landscape transcript sizes were measured again after the fix and stayed
the same.

The saved-chat check covers five window sizes in Chromium, Firefox and
WebKit. It tests an empty editor before typing, independent personal and
project drafts, the exact reply, a reload and the old transcripts. Eleven
additional cases exercise slow opens, failed sends, mobile menus, filtered
lists and delayed source searches. The tests use disposable databases.
See [Testing on Linux](TESTING.md) for the steps and limits.

Of the core tests, 2,925 passed in an isolated home. The other nine required
installed tools and passed in a separate run covering OCR, model tokenization,
Blender, Rust, Forge and Fabric. Overlapping tests are counted once. The
browser checks cover 11 main views and include drafts, keyboard navigation,
deletion, permissions, error states and recovery. Optional integrations used
simulators where a real job would require hardware, credentials or private data.

The app builder now supports closing and immediately reopening before the browser's
queued close event arrives. A regression test checks both Close and Escape.

The model advisor passed inventory failure, delayed response, low-memory
and retained-draft tests. On a short desktop screen its action buttons
initially opened below the visible area. After the fix they were visible
from 1024 × 576 through 1366 × 768 across four desktop sizes. On a separate
Linux test profile, Firefox and WebKit also passed the advisor and saved-chat
flows. Narrow windows exercise responsive Linux web pages.

The following live checks were recorded during earlier release verification.
On the live owner interface, an operator could cancel a load in Compute,
load Qwen in the agent window and unload it in Model Chat with both drafts
intact. A second test loaded Qwen in Library and reused the same process
for a temporary chat. The 30-minute idle timer released the model.
PC controls opened from all 11 main views at four browser sizes.
In two simultaneous windows, stale Load and Unload clicks issued no
change requests. Each window retained its unsent draft. On two small
arithmetic problems, the three models returned three correct independent
answers and three correct parallel answers plus a correct laptop summary.
These exercises check routing and cleanup. They cannot rank model quality.

The GPU worker switched to Compute and back using the controls in Library.
The CPU server kept its independent services running while its model started
and stopped. Thirty short document, lookup and build checks passed, half
with its model loaded. A separate two-thread compression benchmark ran
offline. The server pairing check used a clean owner profile and a manual
registration transfer to preserve an existing route. New PCs still need
SSH and a local setup step. A single kit grants one job. See [Add PC](ADD_PC.md).

The cache measurement covers the login page. Inference speed depends on the model and hardware.
Retrieval can miss the intended source when unrelated records share common search terms.
Check the evidence and refine the question. During testing, including recurring test labels in a
query put five unrelated receipts ahead of the SQLite note. The persistence test now asks
about the note without adding those labels.

An earlier stress check caught a navigation notice that could disappear before
it could be read. A delayed-response regression now covers that case.
Another process ended early for an unknown reason. The successful smoke
test above is a fresh run and does not establish two-hour reliability. Phone sizes were simulated.
The checks did not require a public tunnel, a paid inference request, a live mining or training job,
or access to any personal archive. Guest chat and the full media editor require separate installations.

## Reproduce the checks

Run these commands at the root of a development installation. Browser checks require
Playwright and its Chromium runtime. The optional model check takes the local model slot
and releases an idle runner. Only run it on an idle machine with a configured model.

```sh
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -B scripts/verify_browser.py --all --jobs 3 --report dist/browser.json
.venv/bin/python -IB scripts/verify_fresh_install.py
.venv/bin/python scripts/benchmark_interface.py --browser
.venv/bin/python scripts/soak_release.py --seconds 475 --interval 6
```

For the optional model check use `.venv/bin/python scripts/verify_native_tools.py --run`.
To isolate the two corrected prompts add `--only read_page --only inbox_search`.
The [model guide](MODEL_TOOLS.md) explains the difference between recognizing a tool,
having permission and executing a valid request.

## Engineering references

- [GNOME navigation guidance](https://developer.gnome.org/hig/guidelines/navigation.html) informed the sidebar, the Home overview and keyboard access to secondary pages.
- [MDN on HTTP caching](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Cache-Control#immutable) describes the content-versioned asset pattern. JARVIS leaves the launch document and authenticated data uncached.
- [Python packaging guidance](https://packaging.python.org/en/latest/guides/installing-using-pip-and-virtual-environments/) explains isolated environments. The installer also exercises [SQLite FTS5](https://www.sqlite.org/fts5.html) and [JSON functions](https://www.sqlite.org/json1.html) with an in-memory database.
- [GitHub release documentation](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases) explains tagged releases. Verify a published checksum against its matching uploaded asset. GitHub can [regenerate source archives with different compression](https://docs.github.com/en/repositories/working-with-files/using-files/downloading-source-code-archives).

## Upgrade

Use a fresh folder, keep a backup of your library and retain the old installation until you have verified the new one.
The release preserves the existing personal-use license. See [3.2.0](RELEASE_3_2.md) for conversation deletion, adaptive reply limits and private mod support.

### Upgrading automatic startup

The Linux service template now allows six minutes for shutdown and uses
[mixed process termination](https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html).
This gives the main process time to restore a remote computer's previous
role before the service manager enforces its deadline.

On a system with the optional login service, compare `systemctl --user cat jarvis.service`
with [the template](scripts/systemd/jarvis.service). Back up your service file
before making changes. The setup script preserves a differing unit.
Keep any custom paths. In the service section use `TimeoutStopSec=360`
and `KillMode=mixed`. After active tasks have finished, run
`systemctl --user daemon-reload`, then `systemctl --user restart jarvis.service`.
Check `systemctl --user show jarvis.service -p ActiveState -p KillMode -p TimeoutStopUSec`.
Expect an active service, mixed mode and six minutes. A forced power loss
can still interrupt cleanup. Verify the remote PC's role after a power loss.
