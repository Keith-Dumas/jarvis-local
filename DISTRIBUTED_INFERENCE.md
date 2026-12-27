# When does a second PC help JARVIS Local?

Two drafts with review solved more tasks. Splitting one model let us
run a larger checkpoint. For everyday use, the laptop stayed the default.
These conclusions come from two separate Linux experiments with synthetic
prompts. Each answers a different question.

## 1. Can two models solve more tasks?

In **Agents → Parallel answers**, a laptop running Qwen 4 35B and a worker
running Qwen3.5 9B drafted answers independently. The laptop then reviewed
both drafts against the original task. Workspace tools were off.

| Route | Code | Logic | Evidence | Passed | Mean time per task |
| --- | ---: | ---: | ---: | ---: | ---: |
| Laptop alone | 6/9 | 3/3 | 3/6 | 12/18 | 6.5 s |
| Two drafts and laptop review | 8/9 | 3/3 | 6/6 | **17/18** | 22.6 s |

The team gained three evidence checks and two coding checks at a cost of
16.1 extra seconds per task. The comparison includes an extra review pass,
so it cannot separate the benefit of another model from the benefit of
more time to reason. Each route ran once per question across two batches.
Some work overlapped other jobs. [All four routes and grading details](AGENT_RESULTS.md)

## 2. Can three PCs run one larger model?

In a separate experiment, llama.cpp split one model across machines over
RPC through SSH tunnels. Each request produced one answer. The laptop had
48 GB RAM and an RTX 4050 Laptop GPU. The two desktops had 24 GB with a
GTX 1060 and 32 GB with CPU inference. Each GPU had 6 GB of VRAM. Each
device had to fit its own weights, cache and working buffers.

| Configuration | Logic | Python | Tool choices | Passed | Code tokens/s | All 16 requests |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Laptop 35B | 3/6 | 6/6 | 4/4 | 13/16 | 29.05 | 38.52 s |
| Three PCs, 35B, original RPC | 2/6 | 6/6 | 4/4 | 12/16 | 17.34 | 134.61 s |
| Three PCs, 35B, batched RPC | 2/6 | 6/6 | 4/4 | 12/16 | 16.44 | 108.66 s |
| Three PCs, 122B | 4/6 | 5/6 | 4/4 | 13/16 | 2.60 | 478.26 s |
| Three PCs, 480B | 4/6 | 6/6 | 4/4 | 14/16 | 0.48 | 2,057.49 s |
| Laptop 35B, reasoning on logic | 6/6 | 6/6 | 4/4 | **16/16** | 30.94 | 54.82 s |
| Three PCs, 35B, batched RPC and reasoning on logic | 4/6 | 6/6 | 4/4 | 14/16 | 15.70 | 122.26 s |

**Where the time went.** The RPC client asked workers which operations
they supported as prompt lengths changed. Batching these checks reduced
451 queries to 22 in one diagnostic with identical output. Across the 16
direct 35B requests, measured tunnel traffic fell from 2.79 to 1.54 GB
and elapsed time fell 19%. Most of the gain came during prompt processing.
Code generation actually slowed from 17.34 to 16.44 tokens/s.

**What the extra capacity bought.** The 97.38 GB 480B file ran across
three CPUs and both GPUs. Loading alone took 778 seconds. The shared
35B with reasoning matched its 14 passes and finished the requests in
about two minutes. All direct configurations missed a separate, harder
timeline question.

### How to read the measurements

- The December 24, 2026 runs used Qwen 4 SC117 35B UD-IQ4_XS, Qwen3.5
  122B A10B Q4_K_M and Qwen3-Coder 480B A35B Heretic IQ1_S. The laptop
  used two-token prediction, the shared 35B used three and the larger
  models used standard decoding. The network mixed Wi-Fi and Ethernet.
- The first five rows used direct answers. The last two enabled reasoning
  only on the six logic tasks. Python ran in an offline sandbox. Tool
  choices were graded without execution. Coding speed counts tokens after
  the first across coding responses. Total time includes failed requests
  and excludes model loading, warm-up and grading.
- This small development set measures one setup. Model families, quantization
  and decoding differ. A repeat study should use unseen cases and report
  variation across runs, including cold starts.

The temporary RPC runtime and model weights are outside the release.
The [worker benchmark](scripts/benchmark_worker_models.py) evaluates
independent models. It cannot reproduce the split-model experiment.
See the [project study](PROJECT.md) for hardware and implementation details.
