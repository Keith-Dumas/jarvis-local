# JARVIS Local 2.1.1

JARVIS is a single-user assistant for Linux. Search your own archives,
check answers against the original records, and keep reviewed memories
available across conversations and local models.

[Watch the 34-second walkthrough](docs/tour.webm) · [Install on Linux](GETTING_STARTED.md) · [Import your first archive](EXPORT_GUIDE.md) · [Architecture](docs/architecture.svg)

![Fictional hiking project on the JARVIS home screen](docs/home.png)

## Start here

On first launch choose **Try a sample note** to practice searching a
fictional file. Open **Tokens → Check hardware** for a model-specific
context estimate. **Agents → Devices** shows which computers are ready.
Use **Ctrl+K** to find any of these from another screen.

Download the source from **Code → Download ZIP** and extract it. In the
extracted folder on Linux with Python 3.11 or newer, preview installation
and create a private Python environment. Installation uses PyPI by default.
The [setup guide](GETTING_STARTED.md) also covers an offline installation.

```sh
python3 install.py --dry-run
python3 install.py
.venv/bin/jarvis --version
.venv/bin/python scripts/demo_archive.py
```

The final command runs a fictional import. Your own archives and model
weights are unnecessary for this check.

## Use your own data

1. Follow the [installation guide](GETTING_STARTED.md) to install JARVIS,
   connect a local model and open the browser interface.
2. Follow [Export your data](EXPORT_GUIDE.md) to request an archive, drop it
   in `~/JarvisInbox`, and check the import. Start with a small test file.
3. Confirm account labels in **Memory → Accounts**. Review proposed
   memories separately. Ask a question with a distinctive search term and
   check the cited source before relying on an answer.

## What the demo checks

The demo imports two fictional Instagram messages into a temporary library,
renames the ZIP and checks that the second scan creates no duplicate.
It searches for “Fernlight” and shows who asked the question, who replied
and the exact JSON location for the answer. The demo runs offline, needs no
model and removes its temporary library on exit.

## Follow a record through JARVIS

Explore the fictional hiking project from [search](docs/library.png) to
[review](docs/memory.png) to [a new chat](docs/chat.png). The project and
the [devices in Agents](docs/agents.png) are simulated. The desktop works
with every optional device disconnected.

![Data flow from archive to local search, reviewed memory, optional training and separate agent tasks](docs/architecture.png)

## What changed in 2.1

- Questions about your own messages filter by confirmed sender and platform.
  If those filters yield nothing, JARVIS can report missing evidence.
- The Agents screen has a time limit. Late answers are discarded. The local
  coordinator has a small reasoning budget for independent tasks.
- Learning searches more conversations and flags adapters that regress on
  evaluation. Review the exact examples before training.
- A fresh-install helper, a fictional walkthrough and an offline release
  checker make it easier to reproduce the setup without a personal library.

## Find your way around

| To do this | Open |
| --- | --- |
| Ask your local model a question | **Chat** |
| Search a ZIP and see who said what | **Library → Search** |
| Confirm your identity and review proposed facts | **Memory → Accounts** and **Review queue** |
| Inspect training examples before approving a dataset | **Learning** |
| Send a separate task to one or more devices | **Agents** |
| Verify, enable or pause a registered PC | **Settings → Computers** |
| Authorize a phone for one hour | **Settings → iPhone** |

## Does adding a second computer help?

On 12 small, strictly graded tasks, the laptop answered 9 correctly by
itself. Two computers with local synthesis got 11 right and took 3.3 times
as long. [See the measurements, limitations and commands](BENCHMARKS.md).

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

Regular chat works with a local Ollama model. **Laptop only** tasks and
multi-device synthesis require the separate native Qwen 4 SC117 setup.
A ready remote device can work independently. Only add trusted devices.
Review and parallel modes share task text with the selected devices. Review
also sends the first draft. Check the recipient label before submitting.

## Protect your data

JARVIS binds its web interface to loopback. Open it only from the intended
local account. Never share a launch URL, browser token, SSH key or server
log. Keep the inbox, database, original archives, working files, model
weights, adapters and backups outside this repository. Avoid posting
screenshots of imported records and use synthetic examples in bug reports.
Local processing still creates sensitive copies and does not protect a
compromised computer. Check third-party model and app settings separately.

Model downloads, training runtimes, OCR and remote hosts are optional and are not bundled. Check their own requirements
and licenses before use. The code under `scripts` includes utilities that can
download large third-party files or start local services. Read each utility
before running it.

## Personal use and commercial inquiries

Under the [JARVIS Local Personal Use License](LICENSE), individuals can
install, use and modify JARVIS privately for free for personal, noncommercial
purposes. You can share this repository link. Contact the original repository
owner for written permission before commercial use, hosting for others or
redistribution. GitHub's built-in rights, including forking on GitHub, remain
intact. This is source-available software with limits on reuse. The license
does not cover third-party models or your personal data.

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
