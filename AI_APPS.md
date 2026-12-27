# Build software with JARVIS

Open **Agents**. Choose the result you want before you send the request.

| Goal | Choose | Result |
| --- | --- | --- |
| Get a plan, critique or answer | **Run task** | Text from the selected model or team |
| Write a program to disk | **Build here → Start build** | Proposed workspace files and checks for you to approve |
| Make a reusable form inside JARVIS | **Build AI app** | A form with buttons that send text to a model |

Start with [installation](GETTING_STARTED.md). **Build here** and generating
or revising a form need the host's native Qwen 4 SC117 setup. The public
installer supplies neither weights nor the native runner. You can open
the example form without a model. To run an action, use native Qwen or
select a ready [paired PC](deploy/agents/README.md). Ordinary Ollama chat
is available independently.

## Build a first program

1. Type your own request in **Agents → New task**. Include a filename,
   an example input and what the program should return. Try the prompt below.
2. Select **Build here → Start build**. Check the proposed path and code.
   Approve only the changes and tests you want.
3. Check the **Saved in** location and each result. A syntax check only
   verifies that the code parses. Look for the output of the self-test.
4. Open **My builds** and choose **Preview source** to verify the saved file.

> Create a Python file named totals.py. Write a function that sums a list of
> whole numbers. Add a self-test that checks an empty list returns 0 and
> [5, -2, 4] returns 7. Run the self-test and report its result.

If **Build here** is unavailable, finish the current job and type or paste
the request into the editor yourself. A restored task can serve as a starting
point. Check the workspace policy if saves are disabled. Approved checks
run in a temporary offline workspace. The sandbox needs Bubblewrap,
`prlimit` and Linux user namespaces. Only approved file writes persist.
Review any program before running it outside JARVIS, where it has your
account's permissions.

To consult documentation, include the exact URL and ask Qwen to use
`read_page`. Review the destination separately. The generated program
does not gain network access from a page approval.

## Find a saved file

Choose **My builds** below the Chat message box or in **Agents**. In Chat
you can also type `/builds`. The window shows your workspace location,
which defaults to `~/JarvisWorkspace`.

- **Find a program.** Filter by language or search for a filename. Use
  **Preview source**, **Copy path** or **Show in folder** when available.
  **Continue in chat** opens an editable request for changes to that file.
- **Find a function.** Enter its name and choose **Search code**. Select
  a matching line. Choose **All files** to return.
- **Reopen a form.** Look for the app name and choose **Open app**.
- **Find a missing result.** Inspect the build's saved paths. The browser
  shows up to 100 recent results, then older AI apps up to 200 entries
  in total within the scan limit. A moved file or README can be
  outside this list. Check the workspace folder directly. A plan, a reply
  containing code or an unsaved app preview does not create a file.

## Try a form

1. With the task editor empty, choose **Agents → Build AI app → Try Build
   Brief**. The sample opens without running a model.
2. Enter “A timer with Start, Pause and Reset buttons” and choose **Python
   desktop**. Check **Run on** before choosing **Write brief**.
3. Use **Copy result** to keep the response. To make the program, paste
   the brief into **New task**, check the proposed filenames and follow
   [Build a first program](#build-a-first-program).

To design a different form, choose **Build AI app**, describe it and select
**Generate app**. For example, ask for a form that turns project notes into
a checklist and a second button that identifies missing dates. Inspect
**View app instructions and JSON**. Use **Change this app → Revise app**
to adjust the design.

A form can have 1–5 required fields and 1–3 actions. Each input accepts up
to 4,000 characters, with 6,000 total. An action sends its instruction and
all field labels and values to the selected model. It returns plain text
without using files, tools, personal memories or previous answers. Keep
secrets out of fields and prompts.

## Save or recover a design

1. Choose **Save app…** or enter a filename under **Save a new app** and
   choose **Review save**. Check the path and instructions.
2. Select **Approve save** to create `apps/<name>.jarvis.json` in your
   workspace. Use an unused name for each version. The file limit is
   16 KiB. It stores the reusable design. Copy any answers separately.
3. Reopen it under **Agents → My builds → Open app**.

If you closed the preview, choose **Build AI app → Restore design** in the
same signed-in tab. Only the latest generated or revised design can be
recovered. Inputs reopen empty. Save before locking or closing the tab.
**Clear draft** removes the temporary design and leaves saved files alone.

## Use a second computer

For a second opinion, type the task, choose **Laptop leads**, select a
trusted PC and leave workspace action requests off. Choose **Run task**.
Keep the task unchanged to use the matching review with **Build from
review** or **Build AI app**. The host runs the build and requests approval.

For a form action, choose **Find PCs** and select the recipient under
**Run on**. Only run the action if you want to share the entered text with
that computer. Recheck your selection after a disconnection. **Stop**
requests cancellation. It cannot recall text already sent.

## Build a standalone app that calls Qwen

The [scoped agent client](AGENT_CLIENT.md) lets a trusted program ask a
running JARVIS instance for a text answer. The supplied client expects
the default local port `8765` and the private client credential in the
default JARVIS data directory. It cannot approve writes or run commands.
Keep credentials out of the app and browser code.

From the project root, check the devices, then send a test to native Qwen
on the host. The second command starts a real task.

```bash
python3 -I scripts/jarvis_agents.py status
printf '%s\n' 'Suggest a test for a timer.' | python3 -I scripts/jarvis_agents.py ask --deadline 120
```

For the optional `jarvis-ask` command used by the app builder's standalone
example, run these commands once at the project root. The link points to
this checkout, so keep the folder in place. An existing file or symlink
at the destination is left alone. If the name is taken, inspect it first
or use the direct command above.

```bash
mkdir -p "$HOME/.local/bin" && ln -s "$PWD/scripts/jarvis_ask.py" "$HOME/.local/bin/jarvis-ask"
```

If your shell cannot find `jarvis-ask`, use its absolute path. A source ZIP
may lose executable permissions. In that case use the direct Python command.
To send a request to a PC, replace `worker1` with a ready ID from `status`.

```bash
printf '%s\n' 'Suggest a test for a timer.' | "$HOME/.local/bin/jarvis-ask" --mode delegate --agent worker1
```

Pass up to 12,000 characters of UTF-8 text on standard input. Parse the
single JSON result. Accept `answer` only if the process exits with code 0
and `status` is `done`. Display it as text. Serialize requests because the
client retains only the latest task. After a timeout or interruption,
check the job ID before retrying. Closing a client may leave its job running.
