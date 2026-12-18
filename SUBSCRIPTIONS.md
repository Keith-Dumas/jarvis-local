# Let an assistant lead a JARVIS task

Open **Agents → Open agent window → Use subscription** in your browser.
Pick an assistant under **Who leads?** No API key is required.
For a fully local task, choose **Laptop only**.

The local Qwen worker must be ready. Add up to four optional workers
under **Devices**. For a first run, choose **Try an example** with
the laptop alone and keep the **15 min** time limit.

## Codex with ChatGPT sign-in

1. Choose **Codex · ChatGPT sign-in**. On Linux, install the native Codex
   CLI and Bubblewrap with `--ro-bind-fd` support.
2. Run `codex login` in a terminal. Choose **Sign in with ChatGPT** using
   a personal Plus or Pro account. Select **Check again** in JARVIS.
3. **Review task** checks your account and allowance online without sending
   the task. Read the preview and recipients, then choose **Send to Codex**.

Codex uses up to two requests to assign roles and review drafts.
JARVIS stops if it detects available credits, exhausted limits or an
unverified allowance. It never switches to the paid API automatically.

## Claude, ChatGPT or another app

1. Choose a **copy and paste** option, then **Review task → Copy request**.
   Paste it into your assistant. Within 15 minutes, paste just the role
   letters into JARVIS, one per worker in order. Select **Run workers**.
2. Review the text, choose **Copy drafts** and paste it into the same
   conversation. Paste its reply into **Final answer** and choose
   **Use this answer** before starting another task or restarting JARVIS.

You control both transfers. JARVIS labels the result as pasted.

## Optional paid OpenAI API

Choose **OpenAI API**. Select a model, enter your key only in
**OpenAI API key**, then choose **Connect for 1 hour**. **Review & send**
opens a preview. **Send to OpenAI** authorizes up to two metered calls
billed separately from ChatGPT. The key stays in server memory until
expiry, **Forget key** or a restart. Closing the tab leaves it active.

## What gets shared

Workers get the task and their roles. The lead gets the task and up to
the first 4,500 characters of each usable reply for review. Remove secrets
from anything you add. JARVIS never automatically attaches inbox records,
chat history, memories or files. Workspace actions are off. Canceling
cannot recall sent text or reverse charges.

## If a task stops

- **Sign-in blocked** — Refresh your login in Codex or use copy and paste.
  Review again if the task, account or devices change.
- **Draft · token limit** — Check **Individual replies** for unfinished
  code. PC reply limits adapt to time left, context space and recent speed.
  The laptop also respects **Settings → Tokens**. A phone uses its own limit.
- **No usable worker replies** — JARVIS skips final review. Read the
  individual errors, shorten the task or allow more time.
- **Final review failed** — If replies are available, **Review on laptop**
  prepares an editable local draft without resending anything.
