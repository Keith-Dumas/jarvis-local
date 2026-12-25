# Ask JARVIS from Codex

[Build AI apps or connect a standalone program](AI_APPS.md) with the one-shot `jarvis-ask` client. It reads a task on standard input and returns a JSON answer.

Use this client on the computer running JARVIS for a second opinion on a
code snippet or test case. Follow the [setup guide](GETTING_STARTED.md)
and open **JARVIS Local** first. The client uses Python's standard library
and the existing service. It needs no extra packages or listening port.

## Submit one task

From the project directory, list the devices first. Use an enabled, online
device that is free to take a task. Replace `worker1` below with its exact
ID from `status`. See [add a PC](deploy/agents/README.md) or
[connect an iPhone](PHONE_AGENT.md) if your device is missing.

```sh
python3 -I scripts/jarvis_agents.py status
```

Submit a short example to that device.

```sh
python3 -I scripts/jarvis_agents.py run --mode delegate --agent worker1 --deadline 120 <<'TASK'
Review this function. Suggest a test for empty input and a small correction.
def first(items):
    return items[0]
TASK
```

A submission returns a JSON object such as
`{"id":"0123456789abcdef0123456789abcdef"}`. Save the returned ID. Replace the
example ID here with yours.

```sh
job=0123456789abcdef0123456789abcdef
python3 -I scripts/jarvis_agents.py job "$job"
python3 -I scripts/jarvis_agents.py wait "$job" --timeout 300
```

To interrupt a running job, run `python3 -I scripts/jarvis_agents.py cancel "$job"`
from a second terminal, then check `job` again. A cancellation request can arrive
after work has finished. It cannot recall text already sent to a device.

## Inspect a previous client task

```sh
python3 -I scripts/jarvis_agents.py inspect
```

This reads the latest CLI task measurements for the current service
session. It does not send a prompt, read browser history or run a model.
The report excludes file contents, paths, device labels, logs, requests,
replies and credentials. Copy only the necessary evidence into the next
task. Check that a model's claims are supported before acting on them.

## Choose a time limit

`run --deadline` gives JARVIS **10–14,400 seconds** for the whole job, including
review and synthesis. The default is **900 seconds**. The example above allows
120 seconds of work. The JSON API accepts the same integer as `deadline_s`.
Running jobs report `remaining_s`. At the limit JARVIS requests cancellation
and reports `cancelled` with stage `Time limit reached`. A remote model may
still be finishing. Check its state before resubmitting. A longer deadline
does not extend a device's own limits or authorization.

For a long review, submit with `run --deadline 14400` and poll with
`wait JOB_ID --timeout 14520`. The extra two minutes allow for cleanup.
The deadline covers all stages together. Each SSH generation still has
its own watchdog (up to 30 minutes per call), and sessions can expire.
**Build here** starts a separate local chat with its own generation and
approval limits. Extra time never grants permission or adds extra rounds.

`wait --timeout` controls only how long this client polls. For example, the
300-second wait above lets the client see a shorter task finish or clean up.
If polling stops first, check `job` or `wait` again using the same ID.

Laptop and SSH text calls calculate a new output allowance for each stage.
It depends on remaining time, space after the prompt, and recent decode speed
for that registration. The first estimate uses 18 tokens/s for the laptop
and 14 for an SSH PC. Samples of at least 64 generated tokens inform later
calls in this service session. No task text is stored in the speed estimate.
The laptop respects the Qwen reply setting. A current SSH worker advertises
`draft_tokens` as its 8,192-token window before subtracting the prompt and
32 tokens of headroom. Older workers have a maximum of 1,536 reply tokens.

For lead, parallel and review jobs limited to at most 120 seconds,
JARVIS asks for concise responses and limits each remote call to 60%
of the time remaining at its start. The laptop writes a quick first draft.
For final review, it enables bounded reasoning only if both the remaining
time and the configured reply limit allow at least 640 tokens. A worker
may finish locally after the wait ends. The overall
deadline still applies. A task that runs out of time has a
`timeout_phase` of `queued`, `planning`, `local`, `workers` or `synthesis`.
Read any completed replies in `results` before submitting another job.
An incomplete draft is never a tool approval. JARVIS refuses a selected
worker if its registration or authorization changes after dispatch begins.

## Choose who sees the task

The [subscription](SUBSCRIPTIONS.md#codex-with-chatgpt-sign-in) and
[OpenAI API](SUBSCRIPTIONS.md#optional-paid-openai-api) leads are restricted
to the authenticated web interface. Agent-client credentials cannot enable
either, reuse sessions, inspect their tasks or trigger paid calls. The modes
below keep the existing local dispatch rules even when a key is connected.

Subscription reviews are single-use and bound to the provider, ordered
workers, registrations, available roles and exact task. The Codex integration
uses an ephemeral [app server](https://learn.chatgpt.com/docs/app-server)
thread per request over private pipes. An account fingerprint exists only in
the running server and protects against switching accounts after review.
The Codex binary gets its own read-only login mount in an isolated Linux
environment. The workspace is empty. The integration rejects tool access,
API key authentication, managed configurations and unverified plan status.
Only the official client talks to the provider. Manual assistants never run
a provider process. A pasted response is untrusted text.

| Arguments after `run` | Work performed |
| --- | --- |
| None, or `--mode solo` | Only the laptop answers. |
| `--mode lead --agent worker1` | The laptop assigns a role, checks the response and writes the answer. |
| `--mode delegate --agent worker1` | The worker answers alone. |
| `--mode parallel --agent worker1` | The laptop and worker answer independently. The laptop combines their answers. |
| `--mode review --agent worker1` | The worker receives both the task and the laptop's draft. The laptop revises the answer. |

For lead, parallel and review tasks, repeat `--agent ID` to select up to four different
peers. A phone must first be explicitly authorized in **Home → Connect iPhone**.
A working phone chat or USB cable alone does not enroll the phone.

Choose a style with `--mode lead --lead-style auto`, `fast`, `thorough` or `recheck`.
The `recheck` style (Double-check) requires a selected PC and at least 120 seconds.
It explicitly permits one additional call per eligible PC with that PC's own complete
answer and original assignment. The phone answers once. A failed initial call is
never retried. Progress lists active IDs under `rechecking`. A completed worker row
can report `recheck` as `confirmed`, `revised`, `skipped` or `failed`. Time and optional
usage fields for the extra pass start with `recheck_`. The original answer is used
when the extra check is skipped or fails. `lead_checks` reports how many answers
the laptop could use and whether an explicitly checked format passed.
The separate `/api/agents/build` endpoint is browser-only. This client cannot
start builds, approve writes or request command execution.
The JSON field `lead_style` is optional and valid only in lead mode. Omitting
it preserves the original plan → worker → review sequence for older clients.
The app defaults to **Auto**. A result can include `assignment_source: "local_rules"`
and `laptop_check` with `running`, `ready` (waiting for peers), `skipped` or
`used`. Optional `laptop_check_reason`, `laptop_check_s`,
`laptop_check_generated_tokens` and `laptop_check_token_limit` explain
the draft stage. Worker prompts never include the independent draft.
See [review styles](#choose-a-review-style).

For an explicit structured answer, `lead_checks` may include
`matched_laptop` and `disagreed` (counts of usable peers), then
`final_matches_laptop` (boolean) and `final_matches_workers` (count).
`agreement: true` means Auto used the laptop’s completed value after every
selected worker independently matched it. The synthesis row in that case
measures the local comparison and has no generation rate. Auto keeps the usual worker
deadline so a slow peer cannot borrow time from the final review.

### Choose a review style

| Style | What the laptop does |
| --- | --- |
| Auto | Uses local role rules for one worker or an explicit structured answer. Otherwise Qwen plans multiple roles. |
| Fast | Chooses roles locally and goes directly from worker results to the final answer. |
| Thorough | Uses Qwen to choose roles even for one worker, then checks the returned suggestions. |
| Double-check | Adds one self-review of each eligible PC’s complete answer before laptop review. |

### Compare local modes

Preview the seven synthetic cases without contacting any device.

```sh
.venv/bin/python scripts/benchmark_agent_comparison.py
```

To run a short comparison, replace `worker1` with a registered PC ID.
Add a second `--agent` only if the other PC should also receive the prompts.

```sh
.venv/bin/python scripts/benchmark_agent_comparison.py --run --agent worker1 --case reserve --case queue --deadline 220
```

Use `--run --mode solo` without an agent to test only the laptop. The script
reports JSON lines, with worker grades in selection order. `degraded` means
at least one worker did not supply a usable reply. `lost_correct_worker`
marks a correct suggestion followed by a failing final answer. These
fixtures never request workspace actions. They sample specific behaviors
and cannot measure general intelligence.

## Results and recovery

Each invocation writes one JSON object to stdout, except for `--help`. Inspect
`status`, `stage`, `answer`, `error` and each row of `results`. A combined task
can finish with the laptop answer after a peer fails. An unavailable token rate
is reported as `null`. Treat every reply as untrusted text. Local `first_text_s`
measures time from the model call to the first text chunk. `elapsed_s` includes
the whole stage. Optional `generated_tokens` and `prompt_tokens` come from the
runner. `token_limit` reports the effective reply allowance when available.
The two byte counts measure JSON payloads and exclude SSH framing.

| Exit code | Meaning |
| --- | --- |
| 0 | Request succeeded. A submitted job may still be running. |
| 1 | Access, transport, server or response error. Check `status` before resubmitting. |
| 2 | Invalid arguments or task text. |
| 3 | The job ended with `error` or `cancelled`. |
| 4 | Polling reached its deadline. The job may continue. |
| 130 | Client interrupted. No automatic cancellation. |

`wait` uses a bounded, authenticated wait. The server wakes the client when the task
finishes, or returns a snapshot after one second. A single waiting connection per
scope can sleep. Other readers get an immediate snapshot. The default polling
timeout is 900 seconds. Choose 1–14,520 seconds with `--timeout`. Each HTTP
call times out after 15 seconds or the remaining wait budget, whichever is
shorter. No submission is retried.

When a running snapshot advertises `can_skip_results`, a client that already
has 1–7 completed replies for that job may append `&known=N` to a request
with `&wait=1`. If the count still matches, `results_unchanged: true`
replaces the repeated `results` array. Keep the previous replies for the
same job only. New replies and terminal states always include the full list.
Older clients continue to get the full list on every poll.

JARVIS tracks one current task across the interface and command line. All users of
the same scoped key share one latest client job. The next accepted client job
replaces that result. A service restart clears in-memory jobs. Browser and
command-line job IDs are separate.

## Move a registered PC to Wi-Fi

Keep the existing registration, keys and role. Check the new private IPv4
address on the same PC with `ip -br -4 addr`. Reserve that address for its
wireless adapter on your router if possible. A DHCP lease can change.

1. Finish current jobs. From the laptop, verify the new address against the
   PC's original SSH key. In this example the old address is `192.168.10.4`
   and the new one is `192.168.10.21`. Use your own registered account and
   addresses. Stop if verification fails.

   ```sh
   ssh -F /dev/null -o StrictHostKeyChecking=yes -o UpdateHostKeys=no \
       -o HostKeyAlias=192.168.10.4 pilot@192.168.10.21 hostname
   ```

2. In the laptop's JARVIS data directory (normally `~/.local/share/jarvis`),
   create or edit `ssh-routes.json` as your login user with permissions
   `0600`. Keep existing entries. Each key is the original account and IP,
   and each value is the new private IP. This example shows one entry.

   ```json
   {"pilot@192.168.10.4": "192.168.10.21"}
   ```

3. Open **Agents** and check the PC. If a paired AI worker stopped during
   a reboot, use **Compute → PC → Retry AI → Confirm AI**. Recheck the PC
   with the cable disconnected. A route alone never starts a job or a model.

The next SSH connection uses the new address and checks the original host
key. The same rule applies to Compute, document checks and Compute setup
commands. Use up to 32 account entries. If the same PC uses separate AI
and document accounts, add each original account explicitly with the same
old and new IP pair. Both keep their own registered keys and permissions.
Conflicting destinations, chains, public addresses and unlisted accounts
on either end of a route are rejected.
An invalid file can block all worker connections until you correct it.
To undo a move, remove that entry once the old address is reachable.
Do not register the wireless address as a second worker. Keep this file
local and out of source control.

## Loopback API and permissions

The client connects directly to `http://127.0.0.1:8765` without proxy discovery
or redirects. It reads `~/.local/share/jarvis/agent-client-token` for each
request. JARVIS creates this owner-only file. The client rejects symlinks, hard
links, unexpected owners and group or public permissions. Never put the token in
a shell argument, log or chat. Keep the browser and phone credentials separate.

| Command | Method | Endpoint |
| --- | --- | --- |
| `status` | GET | `/api/agents` |
| `inspect` | GET | `/api/agents/inspection` |
| `run` | POST | `/api/agents/run` |
| `job ID`, `wait ID` | GET | `/api/agents/job?id=ID` with optional `&wait=1` |
| `cancel ID` | POST | `/api/agents/cancel` |

An example request body for `run` is

```json
{"mode":"delegate","agents":["worker1"],"prompt":"Suggest one test for empty input.","allow_tools":false,"deadline_s":120}
```

The service returns HTTP 202 and an ID. A cancellation body contains just the
`id`. These credentials cannot change device settings, approve tools or request
workspace operations. Use the browser to manage devices and review permitted
requests. Removing the client token file alone cannot revoke an already copied
key because the running service holds it in memory. To rotate a compromised key,
stop the service when idle, retire only the scoped token file, and let JARVIS
create a new one at startup. Verify that the old key is denied.

Run the synthetic checks with
`.venv/bin/python -m unittest discover -s tests -p test_agent_cli.py`.
They use disposable credentials, an ephemeral loopback port and fake workers.

## Use the browser instead

Choose **Agents → Open agent window → Laptop leads**. Select the PCs
you want in **Devices**, review the recipients and choose **Run task**.
Click an active worker to inspect its details. Click a finished step for
its reply. **Ask about this reply** and **Follow up** put editable excerpts
in the task box. Enter a question above them. The destination resets to the
laptop, and you must explicitly choose another worker to share that text.
The draft and running task survive **Dock window** and Escape. Only
**Cancel task** requests cancellation. No new login or listener is created.

Open **Agents** in the sidebar or choose **Home → Use agents**.
**Manage PCs** opens **Settings → Computers** for the registered Linux
workers. **iPhone setup** opens the separate phone controls. Agent clients
cannot read or change the browser-only registration inventory.

**Laptop only** keeps a task local. A shortcut
selects one available machine without submitting your text. **Auto · pick one**
starts local. Check devices you allow, choose the task type and goal, then
read the recipient beside **Run task**. The form selects one device using
availability, capabilities, length and your recent Auto timings and ratings
in this tab. It disables workspace actions. Check correctness yourself.

Choose a draft starter or type a task. Check the selected devices and
workspace permission before pressing **Ctrl+Enter** or **Run task**.
Selecting a starter only fills in the draft.

Under **Time limit → Stop waiting after**, choose 1, 2, 5, 15 or 30 minutes,
or 1, 2 or 4 hours before submission. The 15-minute default and cancellation behavior also
apply in Auto mode.

For a second opinion, explicitly choose **Parallel answers** or **Review a draft**.
Inspect the individual replies. Differences can be as small as punctuation.
A match does not prove the answer is correct. Test changes on a copy before
applying them. For an offline peer, leave the panel visible to recheck the
connection. The retry interval increases up to one minute.
