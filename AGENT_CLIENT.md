# Ask JARVIS from Codex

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

## Choose a time limit

`run --deadline` gives JARVIS **10–1800 seconds** for the whole job, including
review and synthesis. The default is **900 seconds**. The example above allows
120 seconds of work. The JSON API accepts the same integer as `deadline_s`.
Running jobs report `remaining_s`. At the limit JARVIS requests cancellation
and reports `cancelled` with stage `Time limit reached`. A remote model may
still be finishing. Check its state before resubmitting. A longer deadline
does not extend a device's own limits or authorization.

`wait --timeout` controls only how long this client polls. For example, the
300-second wait above lets the client see a shorter task finish or clean up.
If polling stops first, check `job` or `wait` again using the same ID.

## Choose who sees the task

| Arguments after `run` | Work performed |
| --- | --- |
| None, or `--mode solo` | Only the laptop answers. |
| `--mode delegate --agent worker1` | The worker answers alone. |
| `--mode parallel --agent worker1` | The laptop and worker answer independently. The laptop combines their answers. |
| `--mode review --agent worker1` | The worker receives both the task and the laptop's draft. The laptop revises the answer. |

For parallel and review tasks, repeat `--agent ID` to select up to four different
peers. A phone must first be explicitly authorized in **Home → Connect iPhone**.
A working phone chat or USB cable alone does not enroll the phone.

Only `run` reads standard input. Send 1–12,000 characters including newlines.
Keep phone tasks short, especially in review mode where the draft adds context.
Nothing is automatically taken from your chat, inbox or working directory.
Use a pipe or heredoc with only the material you intend to share. Keep credentials
and private records out of prompts. A hosted coding client can see any command
output returned to it, including model answers.

A reusable request for Codex is

> Check JARVIS agent status with scripts/jarvis_agents.py. Ask only the worker to
> review the pasted example for edge cases. Submit the snippet via standard input.
> Wait for the result, check it independently and report any failures. Keep file
> edits, commands and tool approvals outside this delegated task.

## Results and recovery

Each invocation writes one JSON object to stdout, except for `--help`. Inspect
`status`, `stage`, `answer`, `error` and each row of `results`. A combined task
can finish with the laptop answer after a peer fails. An unavailable token rate
is reported as `null`. Treat every reply as untrusted text. Local `first_text_s`
measures time from the model call to the first text chunk. `elapsed_s` includes
the whole stage. Optional `generated_tokens` and `prompt_tokens` come from the
runner. The two byte counts measure JSON payloads and exclude SSH framing.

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
timeout is 900 seconds. Choose 1–3600 seconds with `--timeout`. Each HTTP
call times out after 15 seconds or the remaining wait budget, whichever is
shorter. No submission is retried.

JARVIS tracks one current task across the interface and command line. All users of
the same scoped key share one latest client job. The next accepted client job
replaces that result. A service restart clears in-memory jobs. Browser and
command-line job IDs are separate.

## Loopback API and permissions

The client connects directly to `http://127.0.0.1:8765` without proxy discovery
or redirects. It reads `~/.local/share/jarvis/agent-client-token` for each
request. JARVIS creates this owner-only file. The client rejects symlinks, hard
links, unexpected owners and group or public permissions. Never put the token in
a shell argument, log or chat. Keep the browser and phone credentials separate.

| Command | Method | Endpoint |
| --- | --- | --- |
| `status` | GET | `/api/agents` |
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

Under **Time limit → Stop waiting after**, choose 1, 2, 5, 15 or 30 minutes
before submission. The 15-minute default and cancellation behavior also
apply in Auto mode.

For a second opinion, explicitly choose **Parallel answers** or **Review a draft**.
Inspect the individual replies. Differences can be as small as punctuation.
A match does not prove the answer is correct. Test changes on a copy before
applying them. For an offline peer, leave the panel visible to recheck the
connection. The retry interval increases up to one minute.
