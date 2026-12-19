# JARVIS Local · Switch AI models without starting over

Import your ChatGPT conversations, Instagram messages and documents once.
JARVIS gives your local AI models a shared, searchable library on your
computer. You decide which facts they remember across chats.

Ask **“Where did we agree to meet?”** and open the message your model
cites. In the offline demo, you can trace the meeting place and time back
to the exact message in a fictional Instagram chat. No GPU, model download
or personal files required.

Have a second PC? Let one model propose a code fix and another review it.
Compare both drafts with the final answer and see how long each took.
You choose which devices participate and what to share with outside
assistants.

**Working prototype · 2.5.0 · Linux · Single user · Source available for personal use**

[Watch the 34-second tour](docs/tour.webm) · [Try the offline demo](#try-the-offline-demo) · [See the test results](AGENT_RESULTS.md) · [Licensing and acquisition inquiries](#licensing-and-acquisition-inquiries)

![Fictional hiking project in the JARVIS Local interface](docs/home.png)

## New in 2.5.0

- [See the changes and upgrade steps](RELEASE_2_5.md). Find people on a
  timeline, compare exports and trace a message back to its source.
- [Review how the app learns](LEARNING_RESEARCH.md). Try a writing profile
  with no training or compare three drafts without knowing which model
  wrote each one. See [personal training](TRAINING.md) for prerequisites.
- [Check local model latency](MODEL_PERFORMANCE.md), including the slower
  first load and the faster follow-up questions in the benchmark.
- [Find every screen](USER_GUIDE.md) or open Help in the app.
- [Set up an external model](MODEL_TOOLS.md) and check what it can access.
  In JARVIS press **Ctrl K** and type **external models**. **Tools** lists
  real arguments, example prompts, approval requirements and project scope.
- [Review the performance tests](PERFORMANCE_CHECKS.md) for chat, imports,
  project search and reloading the interface.

## What you can evaluate

| Try this | What to look for |
| --- | --- |
| [Import a conversation](EXPORT_GUIDE.md) | Search messages from multiple exports, check the speaker and open the original source. Reimporting a renamed ZIP should leave one copy in the index. |
| [Review a memory](docs/memory.png) | Choose which proposed facts to save. The library and approved memories persist when you unload a model. |
| [Compare two answers](AGENT_RESULTS.md) | Assign different roles to independent models. Inspect the drafts, elapsed time and final review. |
| [Change who leads](SUBSCRIPTIONS.md) | Keep coordination on the laptop, use an eligible Codex sign-in, or transfer a task and replies by hand to another assistant. |
| [Test another PC](COMPUTE.md) | Enroll a worker with a time limit, run an offline benchmark and follow its progress in Compute. |

## Try the offline demo

Use **Code → Download ZIP** and extract the source. On Linux with Python
3.11 or newer, run these commands in the extracted folder. The installer
uses PyPI by default. The [setup guide](GETTING_STARTED.md) also covers
installation from local wheels.

```sh
python3 install.py --dry-run
python3 install.py
.venv/bin/jarvis --version
.venv/bin/python scripts/demo_archive.py
```

The last command works offline without a model, account or personal files.
It imports a fictional Instagram conversation into a temporary library,
renames the ZIP and scans again. Expect **one import, two messages** and the
answer **“Meet at Fernlight Bridge at nine.”** The demo prints the exact
JSON location and removes the temporary library.

To try the interface, run `.venv/bin/jarvis serve --open` and choose
**Try a sample note**. This starts the regular app with persistent storage.
[Check the inbox and storage settings](GETTING_STARTED.md) before starting
it on a machine that already has JARVIS data.

## Optional Compute workspace

**Compute** is a separate workspace for PCs you manage. Start with an offline
compression test. Choose a worker and thread count, monitor temperatures
and stop one job or the whole queue. A worker can also run GPU memory tests.
The laptop stays usable on its own.

| What you want to do | Where to start |
| --- | --- |
| Connect or remove a Linux PC | [Enroll a PC](COMPUTE.md#enroll-a-pc) |
| Compare CPU and GPU results | [Run an offline test](COMPUTE.md#run-an-offline-test) and [check GPU readiness](COMPUTE.md#gpu-readiness) |
| Schedule a bounded series | [Schedule tests](COMPUTE.md#schedule-tests-on-one-or-more-pcs) |
| See projected earnings and costs | [Estimate hourly earnings](COMPUTE.md#estimate-hourly-earnings) |
| Use an idle laptop | [Spare laptop compute](COMPUTE.md#spare-laptop-compute) |

**Mining is optional and off by default.** The installer includes no mining
binaries and starts no jobs. An AI agent cannot enroll a Compute worker or
approve a mining session. [Pool trials](COMPUTE.md#pool-mining) require
separate third-party software, compatible hardware, acceptance of the
provider's terms and manual review. Estimates are projections. A benchmark
earns nothing and a reported share does not establish payment.

## Choose who reviews the work

![A simulated Codex review of a laptop and second PC solving a pagination problem](docs/subscription.png)

*Fictional task and simulated timings. The [live Codex test](AGENT_RESULTS.md#one-codex-led-coding-task)
used a different problem.*

- **Agents → Use subscription** offers a Codex plan and final review through
  the signed-in CLI. ChatGPT, Claude and other assistants also have a manual
  copy-and-paste workflow. **OpenAI API** is a separate, metered option.
- PC workers adapt their reply limits to context space, time remaining and
  measured speed. JARVIS labels unfinished drafts and shows individual replies.
- **Review on laptop** lets you reuse available work after a timeout.
  Review the new draft before submitting it.

Outside review shares the submitted task and excerpts of worker replies.
JARVIS leaves your library out of agent tasks unless you supply material
yourself. [Check prerequisites, recipients and costs](SUBSCRIPTIONS.md).

## Does adding a second computer help?

In one comparison on 18 synthetic tasks, **Parallel answers** passed
**17/18** and the laptop alone passed **12/18**. The parallel route took
**22.6 seconds** per task on average versus **6.5 seconds** on the laptop.
It also made more model calls. The experiment cannot isolate the effect of
the extra computer. [See the methods, limitations and all four routes](AGENT_RESULTS.md).

## Prototype scope

Text search and the demo work without a GPU. Local chat needs a separate
model server such as Ollama. Laptop-led and subscription tasks currently
require the specific native Qwen 4 SC117 setup. A trusted remote worker can
handle a separate task independently. Model weights, training runtimes and
remote hosts are separate installations.

This proof of concept targets one Linux user. Keep the interface on
loopback. A production deployment would need independent security review,
broader hardware testing and validation on new tasks. Check source citations
and test proposed code before relying on an answer.

[Explore the architecture](docs/architecture.svg) · [View the library](docs/library.png) · [See a local chat](docs/chat.png) · [Compare local agents](docs/agents.png)

## Licensing and acquisition inquiries

**The author welcomes inquiries about commercial licensing or acquiring
the project.** On this repository, choose **Issues → New issue** and title
it **Licensing inquiry** or **Acquisition inquiry**. A brief introduction
and the use case you have in mind are enough. Issues are public. Keep
contact details, financial terms, private data and documents out of the
issue. Agree on a private channel before discussing specifics.

Under the [JARVIS Local Personal Use License](LICENSE), individuals can
install, use and modify JARVIS privately for free for personal, noncommercial
purposes. You can share this repository link. Contact the original repository
owner for written permission before commercial use, hosting for others or
redistribution. GitHub's built-in rights, including forking on GitHub, remain
intact. This is source-available software with limits on reuse. The license
does not cover third-party models or your personal data.

## Find your way around

| To do this | Open |
| --- | --- |
| Ask your local model a question | **Chat** |
| Search a ZIP and see who said what | **Library → Search** |
| Confirm your identity and review proposed facts | **Memory → Accounts** and **Review queue** |
| Inspect training examples before approving a dataset | **Learning** |
| Send a separate task to one or more devices | **Agents** |
| Monitor hardware and run offline tests | **Compute** |
| Verify, enable or pause a registered PC | **Settings → Computers** |
| Authorize a phone for one hour | **Settings → iPhone** |

## Optional features

- [Extract text from selected PDF pages](OCR.md).
- [Prepare a reviewed dataset and check an adapter](TRAINING.md).
- [Connect an iPhone](PHONE_AGENT.md) with a verified public-key pin and a
  time-limited grant. Keep your phone API key private.
- [Prepare a temporary PC](deploy/agents/README.md) for independent tasks.
  Use one restricted key per machine and set an expiration.
- [Delegate a selected snippet](AGENT_CLIENT.md) through the local client.
  Agents can give incorrect answers. Review the suggested change and test
  it before applying it.

## Protect your data

JARVIS binds its web interface to loopback. Open it only from the intended
local account. Never share a launch URL, browser token, SSH key or server
log. Keep the inbox, database, original archives, working files, model
weights, adapters, wallet addresses, Compute registrations and backups
outside this repository. Avoid posting
screenshots of imported records and use synthetic examples in bug reports.
Local processing still creates sensitive copies and does not protect a
compromised computer. Check third-party model and app settings separately.

Optional model downloads, training runtimes, OCR and remote hosts have separate requirements
and licenses before use. The code under `scripts` includes utilities that can
download large third-party files or start local services. Read each utility
before running it.

## Check your installation

In a development environment with the project installed, run the Python suite
and a fresh wheel check from the repository root. Optional hardware and OCR
checks may skip when their local runtimes are unavailable.

```sh
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python scripts/verify_fresh_install.py
```

The browser checks require Playwright and a compatible Chromium installation.
Use a separate disposable test environment. Some benchmark scripts contact
running models and consume resources. They are not part of normal startup.
