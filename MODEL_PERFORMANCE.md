# Model integration and latency

## What to look for in Chat

Try two related questions in the same chat with native Qwen 4. Check
**Sources** after each answer. JARVIS still looks up evidence for the
current question. A later question can use different records.

The line under a completed answer can show **input tokens reused**.
These are tokens that llama.cpp had already processed for this chat.
Hover over the count to see how many new input tokens it evaluated.
**tok/s** measures output generation. A faster start can leave this
number unchanged. A tool call and the answer that follows are separate
generations. A missing measurement is left blank.

For an unloaded model, **Load** prepares the weights. It does not read
your library. **Unload** releases the idle model. A new chat has to start
with an empty prompt slot. When the runner cannot confirm a reset, JARVIS
discards it. Idle timeouts, memory pressure, model changes and a need for
a larger window can also cause a fresh start.

## Where the changes came from

These are local implementations of design patterns from other projects.
The application gains no hosted service, extra package or new permission.

| Reference | JARVIS implementation |
| --- | --- |
| [OpenClaw prompt boundaries](https://github.com/openclaw/openclaw/blob/main/docs/reference/prompt-caching.md#system-prompt-cache-boundary) and [llama.cpp b12977 checkpoints](https://github.com/ggml-org/llama.cpp/blob/b12977/tools/server/server-context.cpp#L4437-L4568) | Keep model instructions, scope, tools and history ahead of changing evidence. Quote fresh excerpts with the current request in the private native runner. Keep the original user message and source snapshots separate on disk. |
| [llama.cpp input counting](https://github.com/ggml-org/llama.cpp/blob/b12977/tools/server/server-context.cpp#L6611-L6658) | Send the same template, messages and tool schemas once. Accept a validated count in a bounded reply. On HTTP 404, 405 or 501 use the earlier template and tokenizer calls. A malformed count cannot authorize a larger prompt. |
| [Open WebUI's Ollama inventory](https://github.com/open-webui/open-webui/blob/main/backend/open_webui/routers/ollama.py) | Share display queries in one web app. Recheck native files for every view. Use two seconds for successful Ollama listings, half a second after errors and one second for GPU display data. Keep RAM, saved settings, actual inference and Runtime checks live. **Models → Refresh availability** bypasses the timers. |
| [HTTPX request encoding](https://github.com/encode/httpx/blob/master/httpx/_content.py) and [HTTPcore idle connection tests](https://github.com/encode/httpcore/blob/master/httpcore/_sync/http11.py) | Use compact UTF-8 requests and bounded stream framing. Reuse at most one idle HTTP connection per local client for metadata and embeddings for up to five seconds. Check the endpoint, process and socket on checkout. Give chat, Stop and model control separate connections. |
| [LlamaIndex selective embedding](https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/base/embeddings/base.py) | Embed each unique string once per batch of up to 16. Restore order and independent vectors. No text or embedding cache across requests. |
| [LangChain result deduplication](https://github.com/langchain-ai/langchain/blob/master/libs/langchain/langchain_classic/retrievers/ensemble.py) and [aiohttp's shared lookup handling](https://github.com/aio-libs/aiohttp/blob/master/aiohttp/connector.py) | In local parallel review, start with the original task and collapse identical drafts before excerpting. Keep individual replies visible. A stopped job can leave a shared health probe while other callers wait for it. |

A long tool conversation also benefits from the existing database pass.
JARVIS records the encoded size of each completed turn in temporary memory.
When a tool adds text, the oldest whole turns can be removed from the
prompt without encoding the entire history again. Saved messages remain
unchanged. The current tool chain stays together.

## Measurements

### Local Qwen 4

The benchmark uses the SC117 UD-IQ4_XS checkpoint, llama.cpp b12977,
a 65,536-token working window and a 32,768-token output allowance.
A temporary database supplies four synthetic questions per run.
A fixture provides one different source for each question. Decoding
is greedy, with the full tool catalog present and execution blocked.
Each answer has to reproduce the six digits from the current source.

An initial experiment tried moving only the tool instructions ahead of
the evidence. The median warm wait changed from 4.76 s to 4.86 s.
Placing the changing evidence at the user boundary reduced it to 2.99 s.
All 12 answers were correct. These three short experiments shared one
runner, erased the slot between layouts and excluded load time.

The end-to-end chat comparison started three separate runners per version.
Order was updated/previous, previous/updated, then updated/previous.
The OS file cache was left in place. Times include work from the start
of the chat request until the first nonempty text event.

| Observation | Previous | Updated |
| --- | ---: | ---: |
| First question from unloaded state, median of 3 | 16.386 s | 18.549 s |
| Follow-up question, median of 9 | 5.265 s | 3.122 s |
| Newly processed input tokens per follow-up, median | 1,067 | 138 |
| Sum of the four waits, median of 3 sessions | 32.109 s | 28.118 s |
| Exact six-digit answers | 11/12 | 12/12 |

The first wait rose by 2.16 s. Each later wait fell by about 2.14 s.
Across four questions the median sum of waits fell by 12.4%. That sum
excludes time spent completing the answers. One prior-version response
failed the exact check on the fourth turn, after its latency was recorded.
It remains in the table. These few trials measure prompt handling for
changing evidence. They cannot establish general accuracy, retrieval
quality or higher output throughput. A single short question can be slower.

A separate Chromium check used the real native model, a disposable empty
library and three short messages. Time from Send to visible text was
16.594 s, 0.578 s and 0.596 s. The browser displayed 0, 3,025 and 3,050
reused input tokens respectively. Both digit checks passed. The test
also exercised Unload. These are single observations with a different
workload from the changing-evidence comparison above.

### Model and embedding traffic

The table uses the mean of two run medians per version on the same
performance profile. Order was previous, updated, updated, previous.
The provider was a local synthetic HTTP/1.1 server returning fixed
responses. GPU display probes used the installed NVIDIA utility.
Each batch of views requests status, Models and Tokens in sequence,
after the first observation. The other tests measured 100 status calls,
50 chat streams of 128 records and 50 batches per embedding case per run.

| Operation | Previous | Updated |
| --- | ---: | ---: |
| Three warm view requests | 55.92 ms | 7.00 ms |
| Manual refresh followed by two views | 55.20 ms | 31.15 ms |
| Running model query | 0.631 ms | 0.182 ms |
| Chat stream transport and parsing | 2.070 ms | 1.666 ms |
| Embedding batch with 16 distinct inputs | 4.301 ms | 2.628 ms |
| Embedding batch with four distinct inputs among 16 | 4.368 ms | 0.975 ms |
| Embedding batch with 16 identical inputs | 4.262 ms | 0.330 ms |

A warm burst of 30 view requests went from 30 model list queries and 20
GPU probes to zero additional probes within the reuse windows. The mixed
Unicode chat request used 21,352 bytes instead of 28,569. Real embedding
and generation time depends on the chosen model and hardware.

### Work around the model

The native count endpoint and the older two-step check agreed on
multilingual text, tools, reasoning and a 23,062-token prompt. On one
loaded runner the long count took 7.93 ms versus 12.24 ms, using the
median of three calls to each path. For 900,000 simulated token IDs,
Python request preparation took 9.95 ms versus 50.84 ms. The simulated
reply shrank from 9,000,026 bytes to 56 bytes. Temporary Python peak
allocation fell from 18.01 MB to 8.11 MB. The simulation excludes the
model's own tokenization time and memory.

A synthetic three-agent review with identical drafts took 10,764 review
tokens instead of 16,583 in the SC117 tokenizer. With three distinct
drafts it took 16,589 instead of 16,586. Identical answers are an
illustration of repeated input. No extra reasoning accuracy is implied.
For a simulated 500 ms PC health probe, the stopped task returned after
100 ms instead of 501 ms in the median of five tests. The shared probe
continued to its own deadline.

## Reproduce

From the checkout, the following checks use synthetic data and require
no installed model. The bridge benchmark starts temporary loopback servers
and reads local GPU status. Compare the same script against both trees by
selecting the relevant source directory with `PYTHONPATH`.

```sh
PYTHONPATH=src .venv/bin/python scripts/benchmark_model_bridge.py
PYTHONPATH=src .venv/bin/python scripts/benchmark_qwen4_prompt.py --legacy
PYTHONPATH=src .venv/bin/python scripts/benchmark_qwen4_prompt.py
PYTHONPATH=src:tests .venv/bin/python -m unittest test_provider_optimizations test_agent_lifecycle test_ollama_transport
```

The following optional benchmark needs an installed SC117 checkpoint and
an idle GPU. Finish any active turn and unload the model first. The check
takes the normal model lock, uses a temporary library, blocks tool execution
and closes its own runner. It never contacts a worker or an external lead.

```sh
PYTHONPATH=src .venv/bin/python scripts/benchmark_qwen4_reuse.py
```
