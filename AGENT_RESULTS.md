# When does a second local model help?

**Parallel answers solved 17 of 18 synthetic tasks. The laptop alone solved 12.**
Those five extra passes cost about 16 more seconds per task on average.
For a quick question, start with **Laptop only**. For a tricky code review,
try **Parallel answers** and check the proposed solution against your tests.

## How the two computers work together

```mermaid
flowchart LR
    T[Submitted task] --> L[Laptop draft]
    T -->|SSH| W[Worker draft]
    L --> R[Laptop checks both drafts]
    W -->|SSH| R
    T --> R
    R --> A[Final answer]
```

Each computer runs its own model. In **Parallel answers**, the laptop
receives both drafts and the original question. It can reject both drafts
and work out a different answer. In **Laptop leads**, the laptop assigns
the worker a role first, then checks its suggestion.

The benchmark used two Linux machines with CUDA and local llama.cpp
inference. The laptop ran Qwen4 35B A3B SC117 UD-IQ4_XS. The worker ran
Qwen3.5 9B Heretic v2 Q4_K_M. See [model revisions and the earlier
baseline](BENCHMARKS.md). These runs used synthetic prompts with workspace
tools disabled. The worker received no personal archives or chat history.

## Four ways to answer the same 18 questions

| Route | Coding / 9 | Logic / 3 | Evidence / 6 | Passed | Total elapsed | Mean per task |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Laptop only | 6 | 3 | 3 | 12/18 | 117.3 s | 6.5 s |
| One remote agent | 4 | 1 | 3 | 8/18 | 247.4 s | 13.7 s |
| Laptop leads | 5 | 3 | 6 | 14/18 | 232.4 s | 12.9 s |
| Parallel answers | 8 | 3 | 6 | **17/18** | 406.7 s | 22.6 s |

Each question earns one point only if the whole answer passes, including
format checks. Parallel answers gained two coding passes and three evidence
passes over the laptop alone. Both got every logic question right. All 72
jobs completed without fallback.

The first 12 scores for the laptop, worker and parallel routes come from
the earlier benchmark. We ran all 18 laptop-led jobs and six additional
tasks on each of the other routes. The results combine one pass per
configuration at different times. Some jobs overlapped other local work.

## What happens with a one-minute deadline?

We reran the **same six additional tasks** in parallel mode with a 60-second
limit per job, including final review. Both configurations used two devices.
The second configuration gave the laptop time to reason during the final
check when the reply budget allowed it.

| Laptop policy | Laptop draft | Worker draft | Final answer | Total service time |
| --- | ---: | ---: | ---: | ---: |
| Quick draft and direct final answer | 2/6 | 2/6 | 2/6 | 76.27 s |
| Quick draft and bounded final review | 2/6 | 2/6 | **6/6** | 94.71 s |

The final review policy added about **3.1 seconds per task** on average.
It passed all 21 required answer fields across six jobs. In three cases,
both drafts failed the exact-answer check.

| Task | Laptop draft | Worker draft | Final review | Service time |
| --- | --- | --- | --- | ---: |
| Bounded queue | Fail | Pass | Pass | 16.59 s |
| Sender identity | Fail | Fail | Pass | 16.10 s |
| Atomic file creation | Pass | Pass | Pass | 13.17 s |
| Evidence filtering | Pass | Fail | Pass | 9.53 s |
| Cache eviction | Fail | Fail | Pass | 15.83 s |
| Deadline accounting | Fail | Fail | Pass | 23.49 s |

The current short-task policy reserves time for review and allows up to
320 reasoning tokens when at least 640 reply tokens fit. A smaller budget
keeps the laptop on the direct path. These times measure work inside the
service. The 18-task table includes client overhead.

## How to repeat the tests

[Install JARVIS](GETTING_STARTED.md), [connect a trusted PC](deploy/agents/README.md)
and start the service. Run the [scoped client](AGENT_CLIENT.md) on the laptop.
Replace `helper` with an idle, authorized worker ID. These commands run real
models and replace the previous CLI task result. Each suite has six prompts.

```sh
python3 -I scripts/jarvis_agents.py status
jarvis_benchmark_route() {
  .venv/bin/python scripts/benchmark_agents.py "$@"
  .venv/bin/python scripts/benchmark_agents.py "$@" --holdout
  .venv/bin/python scripts/benchmark_agent_workflows.py "$@"
}
jarvis_benchmark_route --mode solo
jarvis_benchmark_route --mode delegate --worker helper
jarvis_benchmark_route --mode lead --worker helper
jarvis_benchmark_route --mode parallel --worker helper
```

For each route, add `coding`, `reasoning` and `grounding` across the three
summaries. Sum `elapsed_s` for the client time. The [core and holdout
grader](scripts/benchmark_agents.py) checks fixed answers without executing
generated code.

Repeat the [six workflow questions](scripts/benchmark_agent_workflows.py)
with the current review policy and the shorter deadline.

```sh
.venv/bin/python scripts/benchmark_agent_workflows.py --mode parallel --worker helper --deadline 60
```

Check each participant's `exact` field and sum the six `server_elapsed_s`
values. The direct-only run used an experimental build. To reconstruct that
control in a separate test installation, change just the following line in
[the coordinator](src/jarvis/agents.py) before installing that copy. Start
the test service with the same models and rerun the one-minute command.

```diff
-                verify = final and turn.response_tokens >= qwen4.MIN_REASONING_REPLY
+                verify = False
```

## What the scores can tell us

These small, fixed tests were also used during development. A failed draft
can reflect formatting alone. The review policy changes both the final
prompt and the reasoning budget. The two-device routes also spend more
model calls than a single laptop response. We cannot isolate the benefit
of the second device from extra computation on the laptop.

A useful next comparison is a laptop drafting and revising its own answer
with a similar time and token budget. The core and holdout scripts support
`--mode solo-two-pass`. Use fresh questions and repeat each configuration
before drawing broader conclusions.

## One Codex-led coding task

During development of 2.3, a live browser run used **Agents → Use subscription**
with a signed-in Codex CLI, one laptop and one SSH worker. The separate paid
API connection was off. The test used a synthetic question and no personal
records or workspace tools.

> Write a Python function `first_repeat(values)`. Given a possibly one-shot
> iterable of integers, return the first value encountered for a second time,
> or `None` if all are unique. For example, `[9, 2, 2, 9]` should return `2`.
> Use one pass, expected O(n) time, and do not mutate the input. Return only
> the Python function, no imports, tests or Markdown.

| Stage | Observed time | What happened |
| --- | ---: | --- |
| Codex planning | 2.81 s | Codex assigned implementation and verification roles. |
| Laptop | 21.23 s | Implementation draft, 356 output tokens at 27.90 tokens/s. |
| Second PC | 34.52 s | Verification draft, 717 output tokens at 21.38 tokens/s. |
| Codex review | 4.62 s | The final answer matched the result displayed in the browser. |

The workers ran concurrently. The full task took **41.94 seconds** and two
Codex requests. Both drafts fit the 4,500-character review limit per worker.
Opening the result in another tab recovered all four stages without a new
submission.

The [offline replay](scripts/replay_codex_example.py) includes the reviewed
function and a separate reference implementation. Run it from the repository
root with Python 3.11 or newer.

```sh
python3 -I scripts/replay_codex_example.py
```

The function passed 21,849 input sequences supplied three ways, plus an
early-exit test. All **65,548 checks cover one coding problem**. The replay
tests a fixed answer. It makes no requests and cannot measure how often Codex
would solve the problem again. This run is separate from the 18-task local
comparison above.
