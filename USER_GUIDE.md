# JARVIS Local field guide

Start with **Home**. Press **?** outside a text box for Help or **Ctrl K**
to jump to a page. On a narrow screen open the menu first. For first
installation use [Getting started](GETTING_STARTED.md). For model providers,
connections and all 18 personal tools use the [model and tool sheet](MODEL_TOOLS.md).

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
| Agents | Try a short example with a ready worker. Open the agent window and inspect Individual replies. | Check recipients, completion state and final review. A timeout can leave usable drafts. |
| Compute | Open **Add a worker PC** and follow the separate registration steps. Start with an offline benchmark. | Inspect temperature, status and elapsed time. Stop a single job or use Stop Compute. |
| Activity | Look at Background jobs and Tool audit. | Distinguish indexing progress from a model tool request. Check the search scope before launching a job. |
| Settings → Runtime | Refresh the resource snapshot. | Verify loaded models, available memory and GPU readings. An unknown reading is not zero. |
| Settings → Computers | Check a prepared worker, then enable or pause it. | Verify its profile, availability and expiry. AI and Compute use separate permissions. |
| Settings → iPhone | Verify the server, pin and loaded model, then run a sample. | Authorize a successful test separately to make the phone available to Agents. |
| Settings → Recovery | Review storage requirements and choose a backup type. | Wait for a verified recovery point. Restore into an unused directory and inspect before switching. |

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
