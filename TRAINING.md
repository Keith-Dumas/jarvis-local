# Review personal examples and test an adapter

The library is searchable without training. Use reviewed memories and source
citations for facts that may change. Fine-tuning an adapter is optional and
can cause the model to repeat private phrases.

## Review first

1. Follow [the archive guide](EXPORT_GUIDE.md). Import only your own data.
   In **Memory → Accounts**, confirm your exported identity before choosing
   examples. A matching display name alone is insufficient.
2. In **Learning**, examine the prompt, speaker, date and full context of
   each proposed answer. Exclude sensitive text, exports from shared accounts
   and examples containing material you are not entitled to use. Even a
   preceding message used only for context can contain another person's
   private information.
3. Choose **Training model → Review training dataset**. Check both training
   and evaluation conversations. Keep a separate test set for comparison.
   A saved dataset is sensitive and belongs outside the code repository.
4. Only run a trial when the app reports the selected checkpoint and runtime
   are ready. Begin with synthetic examples. Check quality, unsupported
   claims, formatting and tool calls before activation.
5. Use **Test writing and tools** on eligible Qwen versions. If a new version
   degrades results, use **Roll back Qwen** or **Roll back active adapter**
   for the appropriate model. Review old exports and backups separately.
   A rollback changes which adapter runs, while copies of the data may remain.

### Which replies are eligible?

Open **New ChatGPT conversations** or **New Instagram conversations** in
Learning. Check the roles in context. For your own ChatGPT exports, the
assistant text provides context and the user reply is the target. Instagram
replies require sender confirmation. A suggestion, import or positive rating
is not approval. Keep sensitive examples out of the dataset.

An adapter with a recorded regression cannot be activated. Missing tests or
small evaluation sets are weak evidence even when an adapter is eligible.
Test writing and tool use before switching. An adapter stays on its matching
base model and does not update a paired phone or worker.

## Optional runtimes

The standard Python install provides the application and review screens.
Training requires separate model files, GPU dependencies, permissions and
compatible local runtimes. This repository contains no training weights,
private examples, trained adapters or preconfigured GPU environment.

- `src/jarvis/training_models.py` lists the small-model profiles and pinned
  checkpoints. The optional `scripts/install_qwen_training.py` downloads a
  particular small checkpoint. It does not set up the Qwen 4 lab.
- The experimental Qwen 4 path checks an owner-only lab at
  `~/.local/share/jarvis-qwen4-trial`, a verified checkpoint, a Python 3.12
  environment, a packed-GGUF-capable Unsloth build reporting `2026.12.5`,
  Transformers `5.18.0` and the llama.cpp `b12977` LoRA converter. The
  worker checks for CUDA and packed-model support. The launcher requires
  a working user systemd scope, at least 24 GiB of free system memory and
  5,600 MiB of free GPU memory on device zero. Passing these checks does
  not guarantee a successful run.
- See `src/jarvis/qwen4_trial.py` and `src/jarvis/qwen4_worker.py` for the
  exact layout and checks. A reproducible installer for that experimental
  lab is outside this release. Leave the trial disabled if you cannot
  establish the environment. Never bypass the resource or identity checks.

Keep the original base checkpoint. Test any adapter with its matching base
and verify that deactivation restores the expected behavior.
