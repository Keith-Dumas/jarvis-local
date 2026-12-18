# JARVIS Local 2.0.1

JARVIS is a single-user assistant for Linux. Search your own archives,
check answers against the original records, and keep reviewed memories
available across conversations and local models.

## Start here

1. Follow the [installation guide](GETTING_STARTED.md) to install JARVIS,
   connect a local model and open the browser interface.
2. Follow [Export your data](EXPORT_GUIDE.md) to request an archive, drop it
   in `~/JarvisInbox`, and check the import. Start with a small test file.
3. Confirm account labels in **Memory → Accounts**. Review proposed
   memories separately. Ask a question with a distinctive search term and
   check the cited source before relying on an answer.

## Try the archive demo

After installation, run this from the project directory.

```sh
.venv/bin/python scripts/demo_archive.py
```

The demo imports two fictional Instagram messages into a temporary library,
renames the ZIP and checks that the second scan creates no duplicate.
It searches for “Fernlight” and shows who asked the question, who replied
and the exact JSON location for the answer. The demo runs offline, needs no
model and removes its temporary library on exit.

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

Model downloads, training runtimes, OCR, the separate Mira companion and
remote hosts are optional and are not bundled. Check their own requirements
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
