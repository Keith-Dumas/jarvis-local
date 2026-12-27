# JARVIS Local field guide

Start with **Home**. Press **?** outside a text box for Help or **Ctrl K**
to jump to a page. On a phone, tap the magnifying glass to search. For first
installation use [Getting started](GETTING_STARTED.md). For model providers,
connections and all 30 personal chat tools use the [model and tool sheet](MODEL_TOOLS.md).

## Stay on the page

Use **Load**, **Cancel** or **Unload** at the top for local Qwen. For a second
computer, use **PCs**, **My PCs** or **PC roles**. You can switch an authorized
worker while keeping the open editor or chat draft. Choose **Done** when ready.
See the [controls by task](UNIFIED.md#change-what-is-running-without-leaving-your-work)
or [pair a new PC](ADD_PC.md). Starting a model never submits the draft.

## Pick a starting point

| What you want | Where to go |
| --- | --- |
| Save a conversation and use your library | Home → Personal chat. **Tokens** sits beside the model selector. |
| Try a model or compare replies temporarily | Home → Model Chat. Personal memory and tools stay separate. |
| Make files on this laptop | Home → Build software. In Agents, **Build here** or **Ctrl / ⌘ + Shift + Enter** previews a local build. Review it before starting. |
| Find something you made | Home → My builds. You can reopen a mod or export a scene here. |
| Change the model, token limits, devices or theme | Open **Settings** and use the shortcut buttons at the top. |
| Check what an answer used | Select **Explain this answer’s evidence** below the answer. On small screens it reads **Evidence**. |

## Start a project from Home

**Build software** opens the task editor. **My builds** reopens saved work.
Use [Minecraft mods](MINECRAFT_MODS.md) to build a private recipe.
**Start a project** includes [3D starter files](SCENE_EXPORT.md).
[Ask anywhere](ASK_DESKTOP.md) works with text you choose to share.
See [optional setup](OPTIONAL_SETUP.md) before using **Create image** or **Share with friends**.

Click **Tokens** in Chat to adjust the current model. With local Qwen,
**Maximum** allows a 65,536-token reply. Large replies can shrink to fit
available memory. [See how the limits work](RELEASE_3_2.md).

## Finding a feature

The sidebar opens **Home**, **Chat**, **Agents**, **Library** and **Settings**.
Expand **More tools** for Projects, Memory, Learning, Compute, Security and
Activity. It also has shortcuts to Inbox, Models, Tokens and Tools.

| Where | Choose a group | What you can do |
| --- | --- | --- |
| Library | Browse | Search records or read notes |
| Library | Inbox and files | Import files, preview moves or read scanned pages |
| Library | People | Review senders and conversation history |
| Settings | Models and tools | Choose a model, adjust token limits or inspect tools |
| Settings | Devices | Connect a PC or phone |
| Settings | System | Check performance and make a backup |

The shorter paths below use the section name. For example, **Library →
Search** means **Library → Browse → Search**.

## First five minutes

1. Choose **Try a sample note**. Review it and select **Upload to inbox**.
   Use **Library → Search** to find a distinctive word and open the
   original record. This works without a language model.
2. Open **Models → Set up external AI models**. Start with a downloaded
   Ollama model if you have no native runner. Refresh availability, then
   select that model below the Chat message box.
3. Ask a question about the sample. Check its source. Ask **Use current_time
   to tell me the local time** and verify the call under **Activity → Tool
   audit**. These tests check different capabilities.
4. Open **Tokens → Check hardware** for the selected model. Use the
   estimate as a starting point. Save changes only if you want them to
   persist. Start with a small prompt and leave memory for other programs.
5. Before adding personal files, check the inbox and workspace locations
   under **Tools** and make a backup under **Settings → Recovery**.

## Delete a personal chat

Open the saved conversation in **Chat**. Choose **Delete chat** next to
**Rename**, then confirm. If the conversation changed in another window,
reopen it and check the latest messages first. Finish any running reply
before deleting. There is no undo in the active library.

Deletion removes the conversation title and messages, turn details,
ratings and chat-specific tool arguments and results from this library.
It clears the matching local Qwen prompt cache. The security audit can
retain when a tool ran, its name and whether it succeeded.

A chat and a separately saved item have different lifetimes. Review
approved facts under **Memory**. Check any exports, previously generated
files, training datasets, trained adapters and backups separately.
Restoring an older backup can restore a deleted chat. An outside provider
may also retain information you sent to it. This control cannot guarantee
forensic erasure from storage or remove copies in other apps.

## Chat with models

In **Personal chat**, select **New chat** beside a saved conversation’s
title or **New conversation** in the sidebar. Home → Personal chat also
starts fresh after a saved chat. The sidebar’s **Chat** shortcut returns
to the current thread. JARVIS saves the new chat on the first send.
**Restore draft** brings the last unsent reply back to its original chat.
The option appears in the empty editor until the next successful send.
Switching between saved conversations keeps each unfinished reply with its
own conversation. These drafts live only in this tab. Copy anything you
need to keep before locking, reloading or closing the page.

On a phone, tap **Home → Recent conversations → View all** to open the list
and clear any title filter. In **Conversation sources**, manual library
matches are separate from the evidence attached to a reply.

Use ordinary **Chat** for saved conversations, models installed in Ollama,
workspace tools and questions about your library. For a temporary text
session, open **Model Chat** on Home or at the top of Chat. Opening
the window does not load any weights. Choose a mode and check the recipients
before you send.

| Choice | What it does | What you need |
| --- | --- | --- |
| One model | Loads the native host model on demand and gives one reply | A separate Qwen 4 35B SC117 installation |
| One model → Use another PC | Sends recent dialog text to one selected worker without loading the host model | A ready paired PC |
| Together → Independent | Sends your question to two or three models and shows their individual replies | Native host model and one or two enabled PCs |
| Together → Parallel | Also asks the host model to compare the replies and write a summary | The same selected devices |
| Shared model | Splits a single model across three PCs for one answer | Experimental. Requires a separate, verified private launcher, which is absent from the public release |

**Together** runs independent models. Each sees its own previous exchanges.
In **Parallel**, the host can summarize available replies if a worker fails.
Read the individual answers if the summary fails. Agreement alone does not
establish that an answer is correct.

The temporary host and three-model chats accept up to 8,000 characters per
message and retain only a limited recent history. The server drops these
threads after 30 idle minutes or a restart. **Save text** downloads a copy.
Use it before **New chat**, switching modes or closing. These sessions do
not attach personal chat history, inbox records or tools.

**Shared model** requires explicit handoff and can temporarily release
other models. Ordinary worker enrollment does not install the launcher
or combine memory. If unavailable, choose **Together** to compare models
or open **Agents → One remote agent** to use just one PC.

### Share with friends

This shortcut controls a separately installed guest service. The personal JARVIS
server stays on the host. Keep its private launch URL to yourself. When sharing
is enabled, send the guest URL and guest password separately. The owner can view
active guest conversations. Tell guests before they start typing.
Choose **Stop sharing** to end access. Closing the settings window leaves sharing on.

## Ask about imported messages

1. Open **Chat → Inbox** and search for a distinctive phrase. Search uses
   the local text index and works with the model unloaded.
2. Narrow the source. **Only my messages** includes ChatGPT user turns.
   Confirm your other sender labels in **Memory → Accounts** before relying
   on that filter.
3. Choose **Ask about this** on a result, or select up to eight results
   and ask about those together. Check the excerpts before sending.
4. Open **Explain this answer’s evidence** below the reply when available.
   Check the quoted messages and citations. A partial import or narrow
   filter can leave out relevant evidence.

## Find each feature

| Screen | Do this first | How to check it worked |
| --- | --- | --- |
| Home | Open the sample, a recent chat or an existing project. | The destination opens without sending a message. |
| Chat | Select a model. Use Enter to send, Shift+Enter for a new line. Stop ends a turn. | Confirm the model shown on the answer. Open Sources to check the evidence. |
| Models | Refresh availability after installing weights. Choose the Auto policy or pick one model for a chat. | The picker lists installed chat models. If an explicit selection disappears, reselect a model before sending. |
| Tokens | Choose a model, check hardware, preview an allocation and review its scope. | Reopen Tokens after saving. The response allowance must fit inside context. |
| Tools | Filter by permissions, type a tool name or task and expand a row. | Compare its scope, input types and example with the proposed action. |
| Library → Imports | Add exports to the displayed inbox. Use **Scan inbox now** if watching is paused. | Check progress and warnings. A partial import may have unsearchable attachments. |
| Library → Imports → Import history and reports | On a newer chat export, expand **What changed?**, pick an earlier import and choose **Compare messages**. | Check new, repeated and earlier-only messages. Open a conversation to verify the source. |
| Library → People & timeline | Filter by source, exact sender or UTC dates. Use **Link sender** to group named Instagram or Meta conversations. | Select the saved person. Undo a link under **Manage linked senders**. |
| Library → Inbox organizer | Preview a destination, review conflicts and approve a move. | Check the move history. Use Undo when the previous path is free. |
| Library → Search | Use an exact phrase or narrow by platform, sender, date or thread. | Open the record and surrounding messages. Clear filters if a known record is missing. |
| Library → Instagram people | Check the exact conversation and sender. | Keep ambiguous labels such as Instagram User separate. A display name alone does not establish identity. |
| Library → Images / PDFs | Select a non-sensitive test page. Preview and correct the recognized text. | Publish intentionally and check the result in search. See [OCR](OCR.md). |
| Library → Notes | Review summaries beside their original records. | Confirm statements against the linked text before reusing them. |
| Projects | Create a project, link evidence, add decisions and next steps, then start a project chat. | Check the active project and citations. Approved facts and workspace access remain shared. |
| Memory | Confirm Accounts, review suggested facts and inspect Approved facts and History. | Start a new chat and ask for a saved fact. Correct it at its source if necessary. |
| Learning → New conversations | Pick ChatGPT or Instagram. Read the speaker and context. | Use **Hide repeated replies** to focus on distinct samples. Hidden selections are cleared. |
| Learning | Choose a supported target. Review examples, speakers and held-out conversations. | Compare quality and tool use against the base model before activation. Keep rollback available. |
| Memory → Review queue | Expand **Automatic suggestions from new messages** to choose a local Qwen model. The default is off. | Look in Activity for a job after an eligible import. Check each quote before saving anything. |
| Learning → Writing samples | Choose **Check my writing style**. | With enough approved replies, try “Rewrite this like me” in personal native Qwen chat. |
| Learning → Personal chat adapters | Pick a Qwen checkpoint and select **Compare writing styles**. | Use **Try a blind draft** to choose between three replies before seeing their labels. [Comparison guide](TRAINING.md#compare-a-verified-qwen-adapter) |
| Chat → Web / LAN | Add an exact page address to the message when the control is available. | Review the requested destination before allowing a read. Treat returned text as untrusted. |
| Agents | Try a short example with a ready worker. Open the agent window and inspect Individual replies. | Check recipients, completion state and final review. A timeout can leave usable drafts. |
| Agents → Build here | Name the program, files and tests. Choose **Start build** and review each proposal. | After an approved write, check **My builds**. Read test output separately. [First build](AI_APPS.md#build-a-first-program) |
| Agents → Build AI app | Choose **Try Build Brief** or describe a text form and select **Generate app**. | Inspect the instructions, run a sample and approve a save if you want to keep it. [App guide](AI_APPS.md) |
| Security | Choose **Emergency check** for a local snapshot. Use **Start monitoring** for regular checks while JARVIS runs. | Read Alerts and inspect available evidence. Missing measurements can mean a permission or platform limitation. |
| Compute → Document checks | Preview a workspace document and verify its recipient. | **Run locally** needs no model. An approved remote check shares that file. |
| Compute | Open **Add a worker PC → Add PC** and choose **Test a PC**. | Pick the worker under **Offline benchmark** and choose **Queue test**. Watch temperature and stop the test if needed. |
| Activity | Look at Background jobs and Tool audit. | Distinguish indexing progress from a model tool request. Check the search scope before launching a job. |
| Settings → Runtime | Refresh the resource snapshot. | Verify loaded models, available memory and GPU readings. An unknown reading is not zero. |
| Settings → Computers | Check a prepared worker, then enable or pause it. | Verify its profile, availability and expiry. AI and Compute use separate permissions. |
| Settings → iPhone | Verify the server, pin and loaded model, then run a sample. | Authorize a successful test separately to make the phone available to Agents. |
| Settings → Recovery | Review storage requirements and choose a backup type. | Wait for a verified recovery point. Restore into an unused directory and inspect before switching. |

## Save work and come back to it

- **A program or AI form.** Open **My builds** under the Chat message box
  or in Agents. Search by path or language. Select **Preview source** or
  **Open app**. See [Find a saved file](AI_APPS.md#find-a-saved-file).
- **A task or answer.** Choose **Agents → Save task**, give it a name
  and include the matching answer if offered. **Saved tasks** stores local,
  unencrypted text. Restoring a task prepares a draft. Check the recipients
  before sending again.
- **An unfinished form.** Reopen **Build AI app → Restore design** in the
  same signed-in tab. Save it before locking the tab or generating a new design.
- **A conversation.** Use regular Chat and reopen the thread from the
  sidebar. Temporary model comparisons have their own **Save text** action.

## Keep the app responsive

**Slow first reply.** Open Runtime. Cold startup, prompt reading, retrieval
and token generation are separate costs. The tok/s indicator measures
generation. It does not include the whole wait. Where available, **Load**
prepares the native runner early. **Unload** releases the idle model.
Switching weights or changing context can require a fresh load.

**Input tokens reused.** On supported Qwen replies the line below the answer
shows how much of the input the runner reused. Hover over it to see the
number of newly processed tokens too. A first turn or a change of chat
can show zero. A missing count means the runner supplied no usable
measurement. The figure covers the generation that produced that bubble.
Actual speed depends on the new material, the active model and the machine.

**Slow follow-up.** Stay in the same chat to benefit from reuse. For comparison,
try a new short chat with the same model. If it responds
quickly, narrow the project or source scope. A longer context increases
memory needs and is a ceiling, not a speed setting. Check for concurrent
indexing, training or other GPU work.

**Missing model.** After installing or removing an Ollama model, choose
**Models → Refresh availability**. This forces a fresh check. Normal screen
changes may share a model list for two seconds. The local Qwen installation
is checked independently. See the [model measurements](MODEL_PERFORMANCE.md).

**Incomplete answer.** Inspect the saved chat after reconnecting. Avoid
resubmitting a possible write until you have checked Tool audit and the
destination. For agents, **Review on laptop** can reuse finished drafts.
Save anything you need from a live agent window before restarting.

**Missing device.** A powered computer needs an enabled registration.
Use the [worker kit](deploy/agents/README.md) for AI, the [phone guide](PHONE_AGENT.md)
for OnDevice, or the [Compute guide](COMPUTE.md) for separately authorized
jobs. Use [subscription setup](SUBSCRIPTIONS.md) for Codex and manual review.
The [restricted client](AGENT_CLIENT.md) lets development tools submit
specific tasks. It cannot grant its own permissions.

## Keep evidence, memory and training separate

- **Import** indexes evidence. Keep original exports and sensitive media
  outside the repository. Check [export instructions](EXPORT_GUIDE.md)
  before downloading data. Removing a ZIP does not erase indexed records.
- **Memory** stores reviewed facts across chats and model switches.
  A project narrows evidence retrieval. It does not isolate a different user.
- **Feedback** rates a completed answer. A rating does not authorize training.
- **Training** uses selected examples on a compatible base. Check whose reply
  is the target. Use [the training guide](TRAINING.md) before preparing
  data, starting a trial or activating an adapter.
- **Recovery** protects selected data. Keep workspace files, models,
  original exports and other items omitted from a chosen backup separately.
  Never share a private launch link, registration folder, wallet or API key.
