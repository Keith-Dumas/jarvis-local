# JARVIS Local

**Find the message where an idea started. Build it with a local model. Reopen the files and check what changed.**

JARVIS runs on your own Linux computer. Search a conversation with citations,
draft a tool in **Build software** or build a Minecraft recipe from a form.
A second computer can check the work. Your library stays available when
you switch models.

**3.2.0 · Working prototype · Linux · Single user · Personal use license**

[Try the offline demo](#try-the-offline-demo) · [Install](GETTING_STARTED.md) · [See the research](PROJECT.md) · [Release notes](RELEASE_3_2.md) · [Licensing](#licensing-and-acquisition-inquiries)

## Build a first mod

Open **Home → Minecraft mods**, pick the game and loader, then choose
**Build example**. **Show in folder** opens the project with the JAR
and profile ZIP. Return through **Home → My builds** to edit a recipe.
[Check supported versions and setup](MINECRAFT_MODS.md).

![The Minecraft workshop with a loader selector, example recipe and private build controls](docs/workshop-32.png)

*The screenshots use sample projects, simulated devices and sample model replies. The [earlier video tour](docs/tour.webm) shows an older interface.*

**Managing a saved conversation?** Open it and choose [Delete chat](USER_GUIDE.md#delete-a-personal-chat) beside Rename. Review what remains in backups and saved memories before confirming.

## Three more ways to try it

| What you want to do | Start here | What you need |
| --- | --- | --- |
| Look up a message and its sender | [Import a conversation](EXPORT_GUIDE.md) and open **Chat → Inbox** | Linux and Python. Search works with every model unloaded. |
| Turn a request into a working file | [Build a small program](AI_APPS.md) in **Home → Build software → Build here**, then reopen it in **My builds** | A compatible local Qwen setup. Checks also require a working sandbox and the matching tools. |
| Check an answer on other hardware | [Compare three replies](USER_GUIDE.md#chat-with-models) under **Model Chat** | A laptop model and two configured [workers](deploy/agents/README.md). The rest of the app works without workers. |

## When is an extra computer worth it?

In one 18-task experiment, independent drafts with a final review solved
**17/18** tasks. The laptop alone solved **12/18**. The extra work raised
mean time from 6.5 to 22.6 seconds per task. In a separate experiment,
splitting one 35B model across three computers made it slower and cost it
one correct answer. The laptop remains the default.

[Compare the four agent routes](AGENT_RESULTS.md) · [Read the hardware and model study](PROJECT.md#one-model-across-three-pcs)

![Three replies to the same hike-planning question, followed by the laptop’s summary](docs/parallel-31.png)

**Independent** keeps the three responses separate. **Parallel** adds a
laptop summary. This temporary window sends typed text to the selected
models without giving them Inbox or tool access. **Shared model** depends
on a separate, machine-specific launcher that is excluded from this release.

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

## Explore the project

| Topic | Guide |
| --- | --- |
| Find a feature, control memory or change models | [Field guide](USER_GUIDE.md) · [Model and tool sheet](MODEL_TOOLS.md) · [Security Center](SECURITY_CENTER.md) |
| Import and organize records | [Export formats](EXPORT_GUIDE.md) · [Optional text recognition](OCR.md) |
| Create forms, build software or check a saved file | [AI Apps and Build Brief](AI_APPS.md) · [Rust checks](deploy/RUST_CHECK.md) |
| Use another PC, phone or outside assistant | [PC workers](deploy/agents/README.md) · [Phone](PHONE_AGENT.md) · [Agent client](AGENT_CLIENT.md) · [Subscriptions](SUBSCRIPTIONS.md) |
| Run a bounded utility job or monitor compute | [Utilities](deploy/utilities/README.md) · [Compute](COMPUTE.md) |
| Review examples and evaluate personal writing | [Learning research](LEARNING_RESEARCH.md) · [Training](TRAINING.md) |
| Work across apps and creative tools | [Ask from another app](ASK_DESKTOP.md) · [3D scenes](SCENE_EXPORT.md) · [Studio](STUDIO_EDITOR.md) · [Optional setup](OPTIONAL_SETUP.md) |
| Inspect earlier experiments | [Two PCs](BENCHMARKS.md) · [Model latency](MODEL_PERFORMANCE.md) · [Performance checks](PERFORMANCE_CHECKS.md) · [2.5 notes](RELEASE_2_5.md) |

## What ships

The source, installer, demo and tests target one Linux user. You supply
the model weights and optional runtimes. Local chat supports a separate
server such as Ollama. Native coding and laptop review features need the
supported Qwen setup. Frame Studio, mobile apps and a working shared-model
cluster are separate installations. See the [setup limits](GETTING_STARTED.md).

- An external review can send the task and worker excerpts outside the PC.
  Check the selected recipients and costs before submitting it.
- Security views help inspect local signals. They cannot establish a
  person's identity or guarantee that a system is safe.
- Compute jobs are separate from agent requests. Mining is optional and
  off by default. The installer contains no mining binaries.
- This is an AI-assisted independent project. [Read the case study](PROJECT.md)
  for the design, the developer's role, benchmark methods and known failures.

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
