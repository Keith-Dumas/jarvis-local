# What fits on three consumer PCs?

JARVIS Local started with a practical problem. Switching models meant
explaining a project all over again. I wanted to preserve the exact
message behind a decision and keep working even if a second computer
went offline. The result is a single-user Linux workspace for searching
exports, running local models and checking software changes.

**My role** · I defined the product, assembled the test systems, chose the
workflows and performance targets, reported failures and used the results
to select the deployment. I used Codex extensively for implementation,
tests, debugging and benchmark analysis. The models are third-party
checkpoints. The work here is the software around them.

[Try the offline demo](README.md#try-the-offline-demo) · [Final Linux release](RELEASE_3_3.md) · [Inspect the source](src/jarvis)

## How the pieces fit together

| User action | Implementation | Design decision |
| --- | --- | --- |
| Drop in an export | [Import service](src/jarvis/import_service.py), [staging](src/jarvis/import_staging.py), [database](src/jarvis/database.py) | Inspect archives with limits, identify repeated content by SHA-256 and keep source locations. Keep bulk moves separate from indexing. |
| Find a message | [Inbox lookup](src/jarvis/inbox_lookup.py), [retrieval](src/jarvis/retrieval.py) | Search SQLite FTS5, limit the candidate set, then recheck selected evidence for the current request. |
| Remember a preference | [Memory discovery](src/jarvis/memory_discovery.py), [reviewed examples](src/jarvis/learning_review.py) | Keep searchable records, approved facts and training choices distinct. The model can be unloaded between chats. |
| Build and reopen an app | [AI Apps](src/jarvis/ai_apps.py), [build list](src/jarvis/build_shelf.py), [write review](src/jarvis/write_review.py), [sandbox](src/jarvis/sandbox.py) | Treat a form as data. Show proposed code changes. Check the selected source in an offline copy with a separate approval. |
| Get a second opinion | [Team chat](src/jarvis/team_chat.py), [agent coordination](src/jarvis/agent_lead.py), [worker](deploy/agents/worker.py) | Choose the recipients, bound the job and preserve usable replies when another worker fails. |
| Inspect system health | [Security](src/jarvis/defense_web.py), [utility jobs](deploy/utilities/README.md), [Compute roles](src/jarvis/compute_roles.py) | Separate machine administration from model decisions. A disconnected worker should leave ordinary local chat usable. |

The Python service serves a browser interface written in JavaScript, HTML
and CSS over loopback. SQLite holds the index and conversation state.
Inference can use a local provider or a supported native llama.cpp setup.
Optional paired PCs run independent workers over SSH. Multi-model chat is
a temporary conversation, separate from the main chat with library access.
The optional phone bridge and external leads have their own trust decisions.

## Project history

| Stage | What changed |
| --- | --- |
| 0.x → 1.0 | Local chat and tools grew into an import pipeline, evidence links, reviewed memory, project continuity, optional OCR, recovery and model controls. |
| 2.0 → 2.5 | Introduced paired agents, sizing guidance, an interactive task window, optional outside review, bounded Compute jobs, export comparisons and writing-style evaluation. |
| 2.6 → 3.0.1 | Made builds easy to find again. Added saved tasks, overwrite comparisons, source checks and follow-up edits to a selected file. |
| 3.1 | Added reusable AI forms and Build Brief. The public update also includes grouped navigation, improved Inbox retrieval and three-model chat. |

## Measurements

These are separate engineering experiments on small development sets.
Scores from different tables cannot be combined into a model rating.
The tables contain aggregate measurements. The screenshots are synthetic.

### Search latency

Each revision used the same read-only library with 16 query and filter
combinations, five repetitions per combination and three fresh processes.
The numbers are medians of run medians with warm OS caches. They exclude
browser rendering and inference.

| Operation | Earlier | Revised |
| --- | ---: | ---: |
| First call for a query in the process | 39.69 ms | 23.87 ms |
| Repeat the same search | 40.00 ms | 0.91 ms |
| Recheck a selected result | 0.84 ms | 0.69 ms |

The [lookup cache](src/jarvis/inbox_lookup.py) holds ranked locations,
scores and flags, invalidated on committed changes. That made repeated
lookups about **44 times faster**. It does not make generation 44 times
faster. Broad searches can still return a partial window. In a different
10,001-receipt synthetic manifest test, the first 50 rows improved from
6.99 to 0.81 ms while a full no-match scan rose from 7.15 to 8.93 ms.

In an eight-question retrieval check, the evidence window held every
required record for seven questions before the change and eight afterward.
In a separate ten-question model replay, direct answers passed six checks
and reasoning mode passed five. Finding the right source and interpreting
it correctly remain separate problems.

### Current test hardware

The three Ubuntu systems had 104 GB of system RAM in total. The two
discrete GPUs each had 6 GB of VRAM. These are independent memory budgets.
None of the three machines can automatically allocate the sum.

| Role | CPU | System memory | Graphics | Installed model in the study |
| --- | --- | --- | --- | --- |
| Laptop coordinator | 12-core mobile Core i5, 16 threads | 48 GB DDR4 | RTX 4050 Laptop, 6 GB | Qwen 4 35B SC117 UD-IQ4_XS |
| GPU worker | 6-core AMD desktop, 12 threads | 24 GB DDR4 at 3200 MT/s | GTX 1060, 6 GB | Qwen 4 35B GSQ-RCO IQ3_S |
| CPU worker | Core i5-7500, 4 threads | 32 GB DDR4 at 2400 MT/s | CPU inference | Qwen 4 35B SC117 UD-IQ4_XS |

### Picking the two workers

The benchmark used 25 fixed synthetic prompts at temperature zero. Six
tested code prediction or repair choices, six evidence, three logic, five
tool selection and five reasoning. Answers had to match the expected JSON
type and value. Extra prose, code fences and cutoffs counted as failures.
No proposed tool or generated code was executed. The first 20 requests
allowed 300 output tokens and the final five allowed 600 including a
256-token reasoning budget.

| Worker | Model and context slot | Exact matches | Median generation |
| --- | --- | ---: | ---: |
| GPU | Ornith 9B Q4, 8K | 10/25 | 21.4 tok/s |
| GPU | Qwen 4 35B IQ3_S, 32K, original instructions | 13/25 | 17.5 tok/s |
| GPU | Qwen 4 35B IQ3_S, 32K, revised instructions | **18/25** | 17.5 tok/s |
| CPU | Gemma 4 12B Q4, 8K | 15/25 | 3.4 tok/s |
| CPU | Cascade 3 30B Q4_0_L, 32K | 13/25 | 8.5 tok/s |
| CPU | Qwen 4 35B UD-IQ4_XS, 32K, revised instructions | **18/25** | 7.8 tok/s |

All five tool answers on the first GPU Qwen run had Markdown fences.
Requiring plain JSON recovered all five while keeping the validator strict.
The prompt was revised on this same set. A fresh holdout is needed before
generalizing. The CPU Qwen gained on evidence and logic but passed only
one of six code predictions compared with Gemma's two. It also reached
the token cap once. Cascade overlapped with a file transfer.

The rates exclude model loading, networking and prompt processing. Some
candidate runs used private sockets. The installed workers repeated the
25-task check through the bridge. Both used 32,768-token slots. The slot
size is distinct from the app's per-message and reply limits. A GPU recall
check reached 8,567 input tokens. It did not validate full-window accuracy.

Preview the [benchmark](scripts/benchmark_worker_models.py) offline. The
second command requires an idle, registered worker, the running local
service and the scoped client. Replace WORKER_ID with the selected ID.

```sh
.venv/bin/python scripts/benchmark_worker_models.py
.venv/bin/python scripts/benchmark_worker_models.py --run --worker WORKER_ID
```

### Three independent answers

On two short, sequential sorting questions, all six independent replies
were correct in 9.45 and 10.47 seconds per round. Adding a laptop summary
took 14.51 and 17.54 seconds and both summaries were correct. That checks
routing and follow-up context. Two examples cannot establish a quality
gain. The [earlier two-PC study](AGENT_RESULTS.md) separately measured
accuracy and time across 18 tasks with different hardware and models.

### One model across three PCs

A separate temporary setup split one model across all machines using
private SSH forwards. Each row used six short Python cases, four structured
tool proposals and six logic questions. The speed column covers coding
generation only. Time includes all 16 requests.

| Configuration | Passed | Coding tok/s | Total time |
| --- | ---: | ---: | ---: |
| Laptop Qwen 4 35B, direct | 13/16 | 29.05 | 38.52 s |
| Laptop Qwen 4 35B, reasoning on logic | 16/16 | 30.94 | 54.82 s |
| Shared 35B, direct, tuned | 12/16 | 16.44 | 108.66 s |
| Shared 35B, reasoning on logic | 14/16 | 15.70 | 122.26 s |
| Shared Qwen3.5 122B A10B Q4_K_M, direct | 13/16 | 2.60 | 478.26 s |
| Shared Qwen3-Coder 480B A35B IQ1_S, direct | 14/16 | 0.48 | 2,057.49 s |

The laptop was the best default for these tasks. Batching RPC capability
checks cut measured traffic about 45% and elapsed time 19% for the
direct shared 35B run, yet splitting it still took 2.82 times as long as
the laptop alone. The private launcher, credentials, machine inventory
and weights are excluded. See the [llama.cpp RPC implementation](https://github.com/ggml-org/llama.cpp/tree/master/tools/rpc)
for the underlying approach. The supplied worker benchmark measures
independent models, so it cannot reproduce this table by itself.

## What remains to prove

- Repeat the model comparisons on unseen tasks and report run-to-run
  variation, time to a tested solution and how often a human must intervene.
- Measure longer edits in real projects. Syntax, structure and execution
  checks catch different failures.
- Test clean installations across more Linux hardware. Treat a native
  Windows port and its sandbox as separate validation work.
- Keep [learning experiments](LEARNING_RESEARCH.md) opt-in. Evaluate
  writing style on held-out conversations without publishing examples.
