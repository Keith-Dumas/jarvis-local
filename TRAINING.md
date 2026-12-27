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

When reviewing new conversations, JARVIS rechecks existing approvals
and prefers replies with different wording on the selected platform.
**Hide repeated replies** removes those rows from view and clears their
selection. Showing them again does not approve them. Check a suggested
reply in context even when the wording is unique.

An adapter with a recorded regression cannot be activated. Missing tests or
small evaluation sets are weak evidence even when an adapter is eligible.
Test writing and tool use before switching. An adapter stays on its matching
base model and does not update a paired phone or worker.

## Train and test selected writing replies once

1. In **Learning**, select a Qwen 4 checkpoint. Open **Automatic Qwen training**
   and choose **Train and test my ChatGPT and Instagram replies**. This option
   accepts only approved text exchanges with a confirmed owner. It excludes
   rated JARVIS chats, dated statements, source answers and messages with
   attachments. Existing plans keep their original behavior.
2. Open **Check text** for each exchange you want to include. Check the
   platform and the training or held-out label. Keep at least two conversation
   groups. Choose the installed model or wait for its verified files, then
   **Save and enable plan** and confirm the number of selected replies.
   This replaces the plan for that checkpoint. Later approvals stay out.
3. After five idle minutes, JARVIS waits for the chat model to unload and
   checks available memory. It rechecks approvals, the exact selection,
   conversation split, token limits and checkpoint. The trial stays local.
   If a matching trial is found among the 30 most recent reviewed runs,
   JARVIS uses it again. It preserves existing verified results. For a trial
   without results, it checks the base and candidate on ten fictional writing
   and tool tasks each. The checks run without executing tools or replaying
   your messages.
4. Match the adapter ID in the plan to **Personal chat adapters**. Review
   held-out loss and individual checks. Higher loss or losing a check the
   base passed blocks activation. Newly trained adapters from this plan
   also require a verified evaluation. A completed plan never switches models.
   Use **Use in personal chat** only after reviewing the result.

**Disable this plan** cancels pending work. A stopped or interrupted plan
waits for you to re-enable it. If testing stopped after the trial was saved,
use **Test writing and tools** on that exact adapter or re-enable the same
selection. Run checks manually if an existing result is unreadable or an
untested adapter is already active. **Use base Qwen** clears personal
weights for the checkpoint. **Roll back Qwen** restores the previous
eligible adapter or returns to the base. Both leave trial files intact.

## Try your style before training

Go to **Learning → Writing samples → Check my writing style**. JARVIS
rechecks up to 64 recently approved ChatGPT or Instagram replies, sampling
different conversations first. Repeated wording counts once. At least five
distinct replies from two conversations are needed. Review the sample size
before assuming it reflects your writing in a different context.

In personal native Qwen chat, try “Draft a reply in my voice” followed by
the message you want to send. Only a direct request adds a short statistical
hint about length, capitalization, punctuation and emoji. It has no message
text. Normal chat retrieval still works. Project chats and other providers
do not receive this hint. No adapter or training run is required.

## Check the starting score

Each new Qwen trial measures the starting loss twice on every held-out
example before training. A nonfinite score or a difference greater than
0.001 for any example stops the trial before updates. Successful reports
include the seed, pass count, maximum difference and tolerance in
`baseline_repeat`. This costs one extra evaluation pass. Keep results from
separate runs distinct even if this check passes. Older trials have no
repeat measurement.

## Compare a verified Qwen adapter

1. In **Learning**, select the Qwen checkpoint the adapter was trained for.
   Open **Personal chat adapters** and locate the trial. Each control on the
   card uses that exact adapter, even when two runs used the same dataset.
2. Choose **Compare writing styles** for a six-prompt check. This loads a
   private local runner and pauses regular chat until it finishes. Select
   **Stop Learning job** if needed. Original uses the unmodified checkpoint,
   Profile adds a writing guide to the original, and Adapter uses the selected
   weights without the guide. No model switch or training takes place.
3. Open **Try a blind draft**. Type a fresh, non-sensitive task in up to
   400 characters. For example, ask for a casual message thanking a friend
   for helping with a move. Select **Generate 3 drafts**. Pick A, B or C,
   tie or skip to reveal which version wrote each draft. The drafts are
   shuffled. A cut-short response is marked. The vote stays in the tab and
   never changes approvals or starts training.
4. Compare different tasks and read for accuracy before deciding. Use
   **Test writing and tools** separately. Activation checks still apply,
   including on trials that you can test but cannot activate. If repeated
   runs show different starting scores on the same selection, use each
   trial's own before-and-after numbers. Small samples make generalization
   uncertain.

Both comparisons use a writing profile from only the training replies in
that trial. At least five distinct owner replies from two conversations
must still qualify after held-out groups and skipped rows are removed.
A chat profile can be ready while a particular trial is too small to test.

The comparison uses no tools, retrieval, cloud provider or previous chat
turns. The automatic check returns measurements only. For the blind draft,
the latest Learning job holds the three generated drafts in server memory
until another job replaces them or the service restarts. Other signed-in
tabs on the same server can see those drafts. Neither test writes drafts
to chat history or updates a trial's activation decision.

[What the measurements mean](LEARNING_RESEARCH.md#how-the-writing-comparison-works)

## Check for overlap before a trial

**Learning → Automatic Qwen training** updates its checks when you select
examples. Entire conversations stay together. A repeated prompt or reply
alone is a warning. A complete prompt and reply repeated across training
and evaluation blocks a new run. Uncheck a copy, recheck the split and
review the new selection. The check normalizes Unicode, case and whitespace,
so it can miss paraphrases. Previously saved trials remain readable.

These checks cannot tell whether a draft sounds like you. Compare it with
the base model on unseen messages. [Research and evaluation plan](LEARNING_RESEARCH.md)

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
