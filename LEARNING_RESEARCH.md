# How JARVIS learns from a personal archive

A message can help answer a question without changing a model. The best starting
point is **search for facts, reviewed examples for behavior, and a separate test
for each skill**. For example, a changed address belongs in a source you can
correct. Shorter replies are a writing preference. Choosing the correct tool
is a skill that can be tested against a known result.

## What the labs actually describe

Public sources describe particular systems and time periods. They do not
establish which individual conversations went into any checkpoint.

| Published work | Useful lesson for JARVIS |
| --- | --- |
| [OpenAI on eligible conversations and feedback](https://help.openai.com/en/articles/5722486-how-your-data-is-used-to-improve-model-performance) describes controls on new conversations, measures to reduce personal information, and the possible inclusion of a whole conversation submitted with feedback. [InstructGPT](https://openai.com/index/instruction-following/) used demonstrations followed by comparisons between answers and a learned reward signal. | Keep ratings separate from permission to train. A downvote identifies a failure. A reviewed correction supplies a better answer. Two answers to the same prompt can support a preference comparison. |
| [Meta on Instagram and Facebook](https://about.fb.com/news/2023/09/privacy-matters-metas-generative-ai-features/) distinguishes public posts from private conversations and messages someone shares with an AI feature. [Anthropic's consumer training announcement](https://www.anthropic.com/news/updates-to-our-consumer-terms) describes a choice covering new or resumed sessions. | Treat direct messages as private. A conversation can include multiple authors. Confirm outgoing replies separately and let the user decide what to do with future imports. |
| [Google Research and collaborators](https://arxiv.org/abs/2107.06499) measured memorized passages and overlap with validation sets. [Meta's Llama 3 report, section 4](https://arxiv.org/html/2407.21783v3) describes grouping similar dialogues and prioritizing quality and difficulty. | A message copied across five exports adds little training signal. Preserve the five origins for evidence. Count distinct writing samples and check for duplicates across evaluation and training. |
| [Ai2's Tülu 3 work](https://allenai.org/blog/tulu-3-technical) emphasizes source quality, overlap checks and evaluation with verifiable outcomes. Its [Open Instruct implementation](https://github.com/allenai/open-instruct/blob/main/decontamination/README.md) can compare a specific role using text or vectors. | Hold out entire conversations. Use deterministic checks for tool names, arguments, citations and permission boundaries. Read actual drafts separately for tone. |
| [The Qwen3 team](https://qwenlm.github.io/blog/qwen3/) describes separate stages for reasoning, general instructions and agent capabilities. | Test a personal adapter for style and for retained skills. This is a public example of staged training. It does not document the recipe for a particular Qwen 4 variant. |

## What is implemented locally

| Task | How it works | Boundary |
| --- | --- | --- |
| Track evidence | SHA-256 identifies files. A verified ZIP receipt can reuse parsed chat records. Each new archive still receives its own origins. | Missing entries in a later export do not prove deletion. Matching filenames do not prove identity. |
| Retrieve facts | Text search is always available. Both optional embedding paths check the same model and either supported vector format. Approved facts remain editable. | No permanent training is required. Withdrawing a record does not erase a previous answer, saved fact, backup or trained adapter. |
| Organize people | A private name can group selected Instagram and Meta labels in particular conversations. | Linking a person does not confirm an owner, change the export or approve training. |
| Suggest memories | Rules still work without a model. A separate opt-in can send up to five eligible new statements per complete import to one installed native Qwen 4 checkpoint. | Only a pending suggestion is created. The UI shows the source and quote. No network model fallback, tools, automatic approval or automatic enrollment in training. |
| Draft in your style | In personal native Qwen chat, a direct request such as “Rewrite this like me” can use a numerical summary of approved replies. | No examples enter the style hint. Ordinary chat retrieval remains a separate source of context. This feature is off for project chats and other providers. |
| Check training quality | Existing Qwen trials hold out conversation groups. New runs also compare normalized prompt-and-reply pairs across the two sides before allocating the model. | Exact repeated pairs block a new run. A repeated prompt or answer alone warrants review. Wording changes, near duplicates and related conversations can still cross the split. |

### Design references

[Khoj](https://github.com/khoj-ai/khoj/blob/master/src/khoj/processor/content/text_to_entries.py#L154-L181)
checks existing content before embedding. [Context Use](https://github.com/onfabric/context-use/blob/main/context_use/core.py#L271-L316)
separates archive parsing from memory work. [Timelinize](https://timelinize.com/docs/importing-data)
provides a chronological way to explore imports. [Botmem](https://github.com/botmem/botmem/blob/main/apps/web/src/components/contacts/ContactDetailPanel.tsx#L180-L338)
supports reversible contact management. [PersonaMCP](https://github.com/robyroro/PersonaMCP)
profiles outgoing writing. JARVIS implements its own SQLite queries, local jobs
and review checks. None of those services needs to be installed.

## Synthetic measurements

These are narrow local tests using fictional text. They measure data handling,
not how much smarter a model gets. Results vary with disk cache and load.

| Check | Result |
| --- | --- |
| Index 12 chunks with the CLI and then the app, or in the reverse order | Previously 12 extra model inputs. Now zero extra in either direction. A fake provider counted inputs. |
| Select the first 16 pending chunks from 7,000 messages in one source | The earlier SQL query took 31.63 ms median. The new query took 2.04 ms median over 15 alternating runs. This excludes model inference. |
| Repeat import of a ZIP with 6,000 unchanged Instagram messages and a changed side file | Parsing and staging fell from 105.8 to 44.2 ms. End-to-end import fell from 336.1 to 289.5 ms. This includes the remaining indexing work. |
| Compare two exports with the same 10,000 ChatGPT messages | Median time fell from 85.1 to 51.8 ms across four runs per version. SQL statement count fell from 10,003 to 3. This case has no changed messages. |
| Compare two exports with 100,000 distinct origins each | About 0.59 seconds for 80,000 shared records and 20,000 unique to each side. |
| Page through 120,000 dated entries | About 1 ms median for 24 recent entries and 21 ms for an older, less frequent source. |
| Generate a style profile from 50 reviewed synthetic conversations | About 33 ms median with a fresh snapshot. Requests with an unchanged snapshot reuse aggregate numbers. |

### Native Qwen smoke tests

The installed SC117 checkpoint processed two fictional first-person messages
in one request in 31.1 seconds including startup. The importer filtered out a
fictional assistant statement and a credential-related line before inference.
Qwen returned two supported suggestions. Zero facts were approved.

In a separate greedy-decoding check, five synthetic lowercase replies with
a four-word median produced a style hint. The same three drafting prompts
produced 16, 6 and 63 whitespace-separated words without the hint and 6, 5
and 4 with it. All three guided drafts began in lowercase. One baseline
response discussed the request instead of going straight to a draft.
This was a small prompt comparison on fictional text. It measured length
and formatting, with no judgement of a real person's voice.

## How the writing comparison works

**Learning → Personal chat adapters → Compare writing styles** compares a
single reviewed adapter with two alternatives on the same native checkpoint.
The evaluation reconstructs the approved dataset and its held-out groups,
verifies the adapter and skips overlong examples omitted during training.
Only measurements of up to 64 eligible training replies enter the profile
instruction. The runner receives no original conversations. Approval and
trial checks run again before the result is shown.

Six fictional writing prompts run in all six possible orders of the three
versions. Each version runs first, second and last twice. The comparison
uses one local runner, greedy decoding, seed 17, a 96-token response limit
and no prompt caching. Original and Profile use adapter scale zero. Adapter
uses scale one. Only Profile includes the aggregate style instruction.

| Measure | Interpretation |
| --- | --- |
| Required words | Completed replies containing the requested words or supported variants. An appropriate synonym can still miss the check. |
| Finished replies | Nonempty answers that ended normally without a tool call. Truncated replies do not count. |
| Format match | For each comparable trait, calculate the absolute difference in percentage points between training and generated replies. Subtract the mean gap from 100. Traits are initial lowercase letters, ending punctuation and emoji use. This measures surface formatting only. |
| Median words | Typical length of completed replies. The sample and drafts use the same word counter. |
| Median time | Middle request time in the local runner including prompt reading and generation. Model startup is excluded. |

A blind draft adds a human check. The user supplies one new writing task,
the model generates three replies in shuffled order, and the tab reveals the
labels after the vote. Choices carry no training permission. The automatic
and blind comparisons never replace the saved writing and tool evaluation.

## How to decide whether training helps

1. Start with the [training guide](TRAINING.md). Curate distinct replies in
   different contexts. Inspect incoming text too. Treat names, account details,
   private dialogue and credentials as sensitive. Automated checks can miss them.
2. Reserve a fixed set of unseen conversations **outside** the review pool
   when comparing several plans. A deterministic split can still change when
   groups are added. The style profile can use all currently approved examples,
   including internal holdouts, so keep the external test set separate.
3. On the same prompts, compare the base model, the base with an explicit
   writing request, and a candidate adapter. Keep decoding settings and source
   access consistent. Randomize the order of drafts before rating them.
4. Record wins, ties, factual errors, invented details, accidental private
   phrases, tool errors, first-token time and peak memory. Run **Test writing
   and tools** before activation. Keep the base if the gain is unclear.
5. For future work, collect explicit corrected answers and paired preferences
   with separate review. Test near-duplicate detection on the small approved
   set using [DataTrove's staged approach](https://github.com/huggingface/datatrove/blob/main/examples/minhash_deduplication.py)
   as a reference. Measure false matches before excluding anything.

JARVIS has no new reward-model or reinforcement-learning trainer. These tests
do not establish an accuracy gain. They make a future comparison more reliable.
