# When is a second computer worth the wait?

**New in 2.2** · [Compare four routes on 18 tasks and see the one-minute review experiment](AGENT_RESULTS.md).
The historical 12-task baseline below contributes to that comparison.

For quick questions, choose **Agents → Laptop only**. For a harder coding
problem, select a trusted PC and try **Parallel answers**. Both devices see
the submitted task, answer independently and the laptop produces a final
answer. **One remote agent** sends the task to just that worker.

## JARVIS 2.1 measurements

We ran six short tasks and a separate set of six on each route. Six check
coding and debugging, three check reasoning and three check whether the
answer follows supplied evidence. Each task earns at most one point.

| Route | Code / 6 | Reasoning / 3 | Evidence / 3 | Total / 12 | Median time per task | Total elapsed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Laptop only | 4 | 3 | 2 | 9 | 6.30 s | 82.76 s |
| One remote agent | 3 | 1 | 2 | 6 | 13.76 s | 165.43 s |
| Parallel answers | 5 | 3 | 3 | 11 | 21.43 s | 273.37 s |

The parallel route got one more coding problem and one more evidence
question right than the laptop did alone. It took about 3.3 times as long.
All 36 jobs completed without fallback. The laptop supplied the final answer
in parallel mode. That route also used an extra generation for synthesis.
The experiment cannot isolate the value of an independent second opinion
from the effect of spending more tokens.

The laptop ran [Qwen4 35B A3B, UD-IQ4_XS](https://huggingface.co/SC117/Qwen4-35B-A3B-abliterated-UD-GGUF/tree/4506910f25535c114bb2139213518677e6c1335e)
with a 320-token reasoning budget. The SSH worker ran
[Qwen3.5 9B Heretic v2, Q4_K_M](https://huggingface.co/tpnlabs/Qwen3.5-9B-heretic-v2-TPN-GGUF/tree/187b5453e0791afc1f412edb66d1695b15a2bb2b)
with a 256-token budget. Both used local llama.cpp and greedy decoding.
Standalone median model-reported generation rates were 28.6 and 20.9 tokens
per second respectively. These rates include reasoning tokens. A user may
wait several seconds before any text appears. The 12 parallel tasks used
7,074 bytes of application request and response payload on the worker link,
excluding health probes, SSH, transport overhead and initial setup.

## JARVIS 2.1.1 application memory

These local microbenchmarks use fictional text. The numbers measure peak
temporary Python allocations with `tracemalloc` during each operation.
They exclude the input, the running model and the rest of the application.

| Operation | Previous peak | New peak |
| --- | ---: | ---: |
| Encode a 1,024-message chat before compression, 4.25 MB output | 34.0 MB | 4.32 MB |
| Iterate text chunks for a 120,000-line note, 3.24 MB input | 17.91 MB | 0.018 MB |

The chat produced the same bytes and the note produced the same 2,449
chunks. Chunk iteration took about 75 ms instead of 34 ms on this host.
The lower peak comes at a small CPU cost. These are decimal units and
do not predict model speed, total process memory or end-to-end import time.

## Repeat the experiment

Start JARVIS, [connect a trusted worker](deploy/agents/README.md), and use
[the scoped client](AGENT_CLIENT.md) to check the worker ID. Use a quiet
machine. Replace `worker1` with the registered ID. The following commands
run real models on synthetic prompts. They do not execute generated code or
ask the models to search your inbox. Run one benchmark at a time.

```sh
python3 -I scripts/jarvis_agents.py status
for mode in solo delegate parallel
do
  .venv/bin/python scripts/benchmark_agents.py --mode "$mode" --worker worker1 --timeout 115
  .venv/bin/python scripts/benchmark_agents.py --mode "$mode" --worker worker1 --timeout 115 --holdout
done
```

Inspect [the tasks and grading code](scripts/benchmark_agents.py) before
interpreting results. Add the coding, reasoning and grounding scores across
both summaries. The grader can reject an otherwise plausible answer for
using the wrong format. The fixed tasks were also used during tuning. They
are not a blind test of general ability or refusal behavior.

These results come from one pass per configuration on two Linux machines
with CUDA acceleration. Modes ran at different times. The first laptop job
included startup, and some parallel tasks overlapped unrelated local checks.
Repeat runs on your own hardware before drawing conclusions. Use the same
model builds, change one setting at a time and consider testing two local
passes with `--mode solo-two-pass`. No phone participated.
