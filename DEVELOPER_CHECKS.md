# Checks for Linux contributors

For the graphical setup, see [Start here](FIRST_RUN.md).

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

To try the interface, run `JARVIS_IMPORT_WATCH=0 .venv/bin/jarvis serve --open` and choose
**Try a sample note**. This starts the regular app with persistent storage.
[Check the inbox and storage settings](GETTING_STARTED.md) before starting
it on a machine that already has JARVIS data.

## Check your installation

For optional developer tests, install the wheel build tools in the project environment.
The first line contacts the configured Python package index. Run from the repository root. Optional hardware and OCR
checks may skip when their local runtimes are unavailable.

```sh
.venv/bin/python -m pip install 'setuptools>=75' wheel
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python scripts/verify_fresh_install.py
```

[Run the browser checks](TESTING.md) to repeat the saved-chat journey or
test every browser suite. They require Playwright and a compatible Chromium installation.
Use a separate disposable test environment. Some benchmark scripts contact
running models and consume resources. They are not part of normal startup.
