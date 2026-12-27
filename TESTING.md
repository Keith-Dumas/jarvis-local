# How to test JARVIS on Linux

Start with a clean development copy of the release and a disposable Linux
account. Use the project virtual environment. Run these commands from the
folder containing `install.py`. The first two commands download test tools.

```sh
.venv/bin/python -m pip install playwright 'setuptools>=75' wheel
.venv/bin/python -m playwright install chromium
.venv/bin/python scripts/verify_browser.py --jobs 2 --report dist/chat.json
```

The quick check covers starting and reopening a conversation, switching
drafts, delayed responses, failed sends, deletion and a 10,000-message
history. The report lists each suite, time and result. It also records a
digest of the tested files. A missing report or an unfinished run is a
failure. Investigate failures before rerunning.

## Reproduce the original complaint

1. Open Personal chat and choose a saved conversation. Type a distinctive
   reply and leave it unsent.
2. Choose **New chat** beside its title. **Before typing**, verify that the
   message box is empty, focused and ready. The older transcript, project,
   search results and selected row must disappear.
3. Choose **Restore draft**. Verify the earlier conversation and its exact
   reply return together. Switch to a second thread and back. Neither
   conversation should acquire the other's text.
4. Start fresh and send a short message through the test provider.
   Confirm the submitted chat ID is empty, with no project attached.
   Wait for the expected reply. Reload and open the new chat from Home.
   Match both messages to one new saved conversation. Check the two earlier
   transcripts for unintended changes.
5. Repeat using touch. Open the menu again while a saved chat is loading.
   Dismiss the menu and tap **New chat**. Reject the first send, then check
   that the failed message is editable and the earlier draft is recoverable.

The scripted version uses a temporary database and scripted replies. The
tests intentionally inspect the screen before filling fields. Replacing a
field with the next question can otherwise erase the evidence of a defect.

## Check everyday desktop actions

- At 1024 × 576, open **Chat → More tools**. Check that **Lock this tab**,
  **New conversation** and **Find a chat** stay visible. Close More tools.
- Search saved chats, open one and type a reply. Start a new conversation,
  type a different draft and return to the saved chat. Check both drafts.
  Clear the search and check that older pages contain no duplicate entries.
- With a draft present, use **Ctrl K** for “web search”, “search messages”
  and “write code”. Expect an empty public query, the local search field
  and a build editor, respectively. Opening these destinations sends nothing.
- On a disposable PC registration, close **My PCs** while a failed check is
  still pending. Reopen it and check the status and retry action. In temporary
  **Model Chat**, confirm that a failed follow-up can be recovered without
  sending a draft to a replacement registration.

## Run the wider checks

```sh
.venv/bin/python -B -m unittest discover -s tests -v
.venv/bin/python -B scripts/verify_browser.py --all --jobs 3 --report dist/browser.json
.venv/bin/python -IB scripts/verify_fresh_install.py
```

- Review every unit test skip. Some checks require specific installed tools.
  Record which ran and which still need hardware or local software.
- Browser discovery covers `tests/browser_*.py` and
  `scripts/verify_*_ui.py`. Choose 1 to 4 jobs and allow at least 240 seconds
  per suite on slower PCs. A failing, skipped or timed-out suite, changed
  source, or optimized Python invalidates the run. Reproduce one failure
  with `--suite tests/browser_new_chat.py`.
- The browser runner copies an allowlist to a temporary folder and gives
  each suite its own home. Its Python guard limits fixture sockets to
  loopback and blocks the separate public search helpers. Other processes
  such as browser engines need their own request guards. Use synthetic
  data throughout. Keep logs, screenshots and browser traces private.
- Fresh install checks the wheel, bundled PC helpers, authenticated server,
  a local model stand-in, import and search. For a release, repeat the
  checks from a new extraction and verify its file hashes.
- Keep live hardware, real accounts and physical phones as separate test
  categories. A browser-sized phone view cannot establish physical device
  compatibility.

## Additional browsers and long sessions

On a Linux host with the required browser libraries, install the optional
engines and repeat the critical journey. Run direct scripts in a clean
development shell with this checkout first on the Python import path.

```sh
.venv/bin/python -m playwright install firefox webkit
export PYTHONPATH="$PWD/src:$PWD/tests"
.venv/bin/python -B tests/browser_new_chat.py --browser firefox
.venv/bin/python -B tests/browser_new_chat.py --browser webkit
.venv/bin/python -B scripts/soak_release.py --seconds 7200 --interval 60 --report dist/soak.json
```

A shorter soak is a smoke test. Only a complete two-hour run with the
source unchanged qualifies for the long-session check. Check cleanup,
database integrity and console errors before calling it a pass.

## Review AI-generated changes

Write the visible outcome and the failure cases before accepting a patch.
Run the new check against the previous revision. Keep the failure reason,
then repeat the same action against the changed build. Review changed
assertions, skipped tests, setup that types over fields, and retries.
Include a fresh installation and a returning user with existing data.

This approach follows [Playwright testing practices](https://github.com/microsoft/playwright/blob/main/docs/src/best-practices-js.md),
[OpenAI's frontend testing workflow](https://github.com/openai/plugins/blob/main/plugins/build-web-apps/skills/frontend-testing-debugging/SKILL.md)
and [GitHub's guide to acceptance criteria](https://github.github.com/spec-kit/guides/agentic-sdlc.html).
[Open WebUI's test harness](https://github.com/open-webui/tests/blob/main/README.md)
is an example of pairing a temporary application with a scripted model.
See [Playwright browser support](https://playwright.dev/python/docs/browsers)
for the differences between WebKit and Safari.

## Model recommendation checks

Use a disposable test profile. Open **Recommend a model** with **Ctrl K**.
Check that the hardware, goal and quant are visible. Try a fresh PC, an
installed candidate and a busy GPU. A refresh must never start inference.
Confirm that **Use in chat** retains a draft and that a failed inventory
refresh prevents use of stale advice. Run the isolated regressions with

```sh
.venv/bin/python -B -m unittest discover -s tests -p 'test_model_advisor.py'
.venv/bin/python -B scripts/verify_browser.py --suite tests/browser_model_recommendations.py
```

The test uses synthetic Linux memory figures, inspects the actual local API
response and blocks external requests. The offline catalog is a starting point.
Compare coding, speed and accuracy with your own tasks before adopting a new model.

## Make the difficult failures repeatable

Use a disposable home and synthetic data. From the source directory, run
these focused checks before the full release suite.

```sh
PYTHONPATH=src:tests .venv/bin/python -B -m unittest -v test_interrupted_receipts test_saved_app_files test_shared_chat test_kit_launcher test_quick_ai test_quick_pc test_quick_docs
.venv/bin/python -B scripts/verify_browser.py --suite tests/browser_recover_chat.py --suite tests/browser_recover_stop.py --suite tests/browser_recover_find.py --suite tests/browser_add_pc.py --report dist/recovery.json
```

| Failure to induce | What must remain true |
| --- | --- |
| Lose the history refresh after a completed reply, then submit the same words again | Both real turns appear exactly once and match the reopened conversation. |
| Hold the refresh request and select Stop | New chat works before the held request completes. A late reply leaves the new editor empty. |
| Fail a search after paging through older chats | A retry returns the matching scope alone. |
| End the import process just before staging | Recovery finds the source again, reindexes once and preserves foreign staging folders. |
| Save 101 newer files after saving an app | The original app stays visible and opens with the same bytes. |
| Approve a replacement for a private executable | Owner execution survives. Other users gain no permissions. |
| Stop shared inference while a worker restores its previous role | Shutdown waits outside the application lock for cleanup. |
| Download a kit, close the dialog, reload and resume | Identity and deadline are unchanged. The correct command is shown for every job. |

The launcher tests run real ZIPs with harmless stand-in installers. They check
folder permissions, nested files, repeated use, invalid paths and arguments.
The browser pairing test simulates the final connection. It cannot prove a
particular machine is reachable. Before relying on a new worker, perform
[the first pairing exercise](ADD_PC.md#walk-through-your-first-pairing)
with a disposable account and then verify removal.

## Check an Ubuntu desktop package

Start with a disposable **installed** Ubuntu 26.04 desktop, a new account,
8 GB RAM, four CPU threads, free disk space and no system Ollama. Keep
personal files and shared folders out of the VM. Take a snapshot before
installing. Use [the graphical steps](DESKTOP_INSTALL.md) inside the VM.

1. Download the .deb in the guest browser. Open App Center, authenticate,
   and find JARVIS Local in Applications. Check that no model downloads
   without a click. Try the sample note before adding a model.
2. Choose **Set up local chat**. Compare the suggested size to free RAM.
   Start a download, run it in the background, refresh, stop it and retry.
   Confirm **Start chatting** selects the actual downloaded model.
3. Ask “What is 12 plus 7? Give just the number.” Check the answer, then
   reopen the conversation, create a new one and check the empty composer.
   Restart the VM and confirm that the model remains available without a
   second download. Distinguish starting the service from loading weights.
4. In **Build here**, request a Python script with an exact expected
   answer. Inspect the proposed write and command. Decline once, verify
   there is no new file, then repeat and allow. Open the saved result.
   Check the printed value separately from the process exit code.
5. Run **Stop JARVIS** and check that any separately installed Ollama
   service keeps working. Repeat setup on a machine with its own engine.
   Verify custom endpoints have downloads disabled. Never use a private
   inbox, a public tunnel or a production worker as a test fixture.

For release engineering, use Python 3.14 and the exact three wheels pinned
in [wheels.sha256](deploy/desktop/wheels.sha256). Pass their directory,
a new .deb filename and the two engine inputs to [the packager](scripts/build_desktop_deb.py).
The archive is the Linux amd64 build from [Ollama v0.40.26](https://github.com/ollama/ollama/releases/tag/v0.40.26).
Use the LICENSE from that tag. The packager checks both digests, retains the
CPU runtime and license, and uses Ubuntu's libgomp. A build without the
optional engine flag requires an existing local engine for first chat.

```sh
python3.14 -IB scripts/build_desktop_deb.py wheels jarvis-local_3.3.1-6_amd64.deb --ollama ollama-linux-amd64.tar.zst ollama-LICENSE
```

## Check saved reasoning on a local Qwen 4 installation

The first check uses a disposable Chat profile at both levels. The remaining
commands compare the same synthetic coding, tool-selection and Inbox cases
at Low and High with a 3,072-token total ceiling per response. Run these
one at a time after unloading any idle laptop model. All generated code
is tested in the offline sandbox. Tool proposals are graded without running
them. These are local tests, independent of the owner's Chat preference.

```sh
.venv/bin/python scripts/verify_local_build.py --think-only
results=$(mktemp -d)
bench=scripts/benchmark_model_quality.py
.venv/bin/python "$bench" --run "$results/low.json" --effort low
.venv/bin/python "$bench" --run "$results/high.json" --effort high
.venv/bin/python "$bench" --compare "$results/low.json" "$results/high.json"
```

Inspect which cases changed, along with total time and incomplete responses.
An identical overall score can hide a new regression. The historical
`--reason` and `--reason-code` runs used shorter output caps and skipped
reasoning for tool selection. Keep those series separate.
