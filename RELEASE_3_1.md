# JARVIS Local 3.1.0

**Linux personal-use prototype · December 24, 2026**

This update collects the work since [2.5.0](RELEASE_2_5.md). The 3.0
milestone completed the workflow for returning to an existing build.
The 3.1 application adds reusable forms and a way to turn an idea into
a coding request with acceptance checks.

[Install the update](GETTING_STARTED.md) · [Find a feature](USER_GUIDE.md) · [Review the experiments](PROJECT.md)

## Try the new workflow

1. In **Agents → Build AI app**, open **Build Brief**. Describe a packing
   checklist that remembers checked items after a reload. Choose a model,
   then request a brief or acceptance tests. Inspect the text first.
2. Put the request in **Agents → Build here**. Review the workspace,
   proposed files and any requested checks. Saving and testing require
   separate decisions. A saved file can still contain errors.
3. Open **My builds → Preview source**. For a supported file, check or
   continue the selected revision. If the file changed, review the new
   comparison before approving another edit.
4. Choose **Save task** to keep the request in the notebook. Restoring a
   task creates a local draft and grants no new permissions.

![Build Brief drafting an offline packing checklist with a reload test](docs/build-brief-31.png)

*Fictional project and simulated model response. Read [Build software](AI_APPS.md)
for the difference between a form, an answer and a saved program.*

## What changed

| Milestone | Feature |
| --- | --- |
| 2.6 | Browse a bounded list of workspace builds and inspect source before reopening a project. |
| 2.7 | Save, search and restore agent tasks. Saving a completed answer is optional. |
| 2.8 | Compare proposed overwrites line by line and reject stale approvals. |
| 2.9 | Check Python syntax or compile one standalone Rust entry point in an offline copy. |
| 3.0 | Jump to builds, saved tasks and completed answers. Continue locally if a team is unavailable. |
| 3.0.1 | Continue editing one selected file with a fresh content check. |
| 3.1 | Create, revise and save text-based AI forms, draft build requests and run form actions on a selected model. |

The update also groups navigation around Home, Chat, Agents, Library
and Settings. Use **More tools** or **Ctrl K** for other features.

- **Inbox** can pin evidence from different pages, recheck citations,
  search with the model unloaded and reuse search rankings until data changes.
- **Chat with models** supports a single model, independent replies and
  parallel replies with a laptop summary. Shared inference is a separate
  experiment requiring an external installation.
- **Agents** supports review styles, longer task budgets, interrupted
  worker recovery and explicit checks for structured tool requests.
- **Security** adds local indicators, paired-device health checks and
  practice decisions. **Compute** adds document checks and switches
  between approved roles on compatible PCs.
- **Installation** now checks for the license and required interface
  files, then validates the installed application imports and assets.

## Upgrade and recovery

Back up the library and workspace before a migration. Keep the old
checkout and environment. Stop the old service when it is idle. Install
into a separate folder using the [setup guide](GETTING_STARTED.md).
Use the same account and verify the data directory before opening the app.
Run the offline sample first and check that the version is 3.1.0. Keep
only one service attached to a library. If a migration has changed the
database, use a matching backup with the earlier application for recovery.

Review any paired [worker profiles](deploy/agents/README.md) separately.
Installing the host does not change the worker or enable mining, cloud
review, training or remote access. The distribution excludes data stores,
personal configuration, models, keys and the test cluster launcher.

## Validation scope

The release checks cover the Python suite, desktop and narrow-screen
browser workflows, a clean wheel, normal and optional payout installs,
the offline import demo, dependency checks and a file-by-file release
review. Browser tests use isolated data and simulated model calls.
[Live model experiments](PROJECT.md) are recorded separately. Hardware,
runtime availability and model accuracy vary. This is a prototype for one
user on Linux. Native Windows has not been validated.
