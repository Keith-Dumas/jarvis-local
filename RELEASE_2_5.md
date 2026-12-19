# JARVIS Local 2.5.0

A working Linux prototype for one person. Your library works without a model.
A local chat model can use it immediately. Personal training is optional.

## Try these first

1. **Find a person.** Open **Library → People & timeline**. Filter by source,
   sender and UTC date. Inspect the thread before linking two labels. You
   can undo a link. It never confirms the owner of an account.
2. **Compare two exports.** Open **Library → Imports → Import history and
   reports → What changed? → Compare messages**. A message missing from a
   later export may simply be outside its date range. Open each origin to
   check the context. Excluded sources stay out of the comparison.
3. **Choose what to remember.** In **Memory → Review queue**, automatic
   suggestions from new messages are off by default. If enabled, a local
   Qwen model can suggest facts from up to five eligible messages after an
   import. Check the sender and evidence before approving a fact.
4. **Try a different writing style.** In **Learning**, review outgoing
   replies from new conversations. Repeated wording is marked. With five
   distinct approved replies from at least two conversations, check your
   writing style and ask native Qwen to draft a reply in your voice.
5. **Connect a model.** Press **Ctrl K**, search for **external models**
   and use **Tools** to check the arguments, project access and approvals
   for a tool. See [model setup](MODEL_TOOLS.md) before sharing tasks
   with another device or an outside service.

## What changed under the hood

- A changed ZIP can reuse previously parsed messages after validation.
  New source locations remain traceable. Invalid cached locations fall
  back to parsing. The app and CLI share indexed vectors.
- Follow-up questions on native Qwen can reuse prompt work within a
  chat. Each question still gets a fresh evidence lookup. Read the
  [timings](MODEL_PERFORMANCE.md) for both warm and cold starts.
- New Qwen training runs reject matching prompt and reply pairs across
  training and evaluation groups. Each held-out baseline is measured
  twice before learning starts. A nonfinite loss or an absolute difference
  above 0.001 stops the trial before the first update.
- **Compare writing styles** tests the original model, a writing profile
  and a specific adapter on six fictional tasks. **Try a blind draft**
  hides the source of each draft until you vote. The vote stays in the
  browser tab. Neither action activates an adapter.

See the [screen guide](USER_GUIDE.md), [training guide](TRAINING.md),
[research and measurements](LEARNING_RESEARCH.md) and
[performance checks](PERFORMANCE_CHECKS.md).

## Install or upgrade

For a new installation, follow [Getting started](GETTING_STARTED.md).
For an upgrade, finish active work, stop the old server and run
`.venv/bin/jarvis backup --library` from the old installation. Keep the
backup private. Back up model files, adapters and external workspaces
separately. Keep the previous application folder.

Install in a fresh folder under the same Linux user. Reuse your existing
data directory and settings. First start with
`JARVIS_IMPORT_WATCH=0 .venv/bin/jarvis serve --open`. Verify the version,
a familiar conversation, library search, approvals and model selection.
Then point your launcher at the new installation and resume your normal
watcher setting. Run one server per data directory. To recover an older
snapshot, restore its backup into a new directory and check that copy
before switching back.

The installer includes no personal archive, model weights, training lab or
worker credentials. The experimental Qwen lab still requires a compatible
local setup. A stable starting score in one run cannot establish that two
runs or two machines produce identical results.
