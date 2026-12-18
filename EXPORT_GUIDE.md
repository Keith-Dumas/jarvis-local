# Bring your exports into JARVIS Local

Open **Library → Imports**. The folder shown there is where JARVIS looks for
new files. On a standard installation it is `~/JarvisInbox`, the **JarvisInbox**
folder inside your home folder.

**Try a harmless file first.** Save a plain text file containing a distinctive
phrase in that folder. While JARVIS is running, wait for the import or select
**Scan inbox now**. Open **Library → Search**, enter the phrase and open its
record. Check the filename and text. This works without loading a chat model.

## Before you add personal data

- Download into a private folder **outside** the inbox first. The watcher can
  start indexing as soon as a file appears stable. Choose only the accounts,
  dates and categories you want searchable across local chats. Keep other
  people's messages, private code, secrets and work documents out unless you
  have permission to use them.
- JARVIS preserves a local copy of each distinct accepted input, including
  media in an archive. Allow space for the original, temporary processing
  files and the search index. Skipping images leaves those bytes in the
  preserved archive. Keep the inbox, library and backups out of shared or
  cloud-synced folders.
- Sign in directly with the service that holds your data. JARVIS needs the
  downloaded file. Keep passwords, verification codes and download links out
  of chats and agent tasks.
- To make a recovery point before importing, open **Settings → Recovery**.
  Choose **Database and retained originals → Start backup**. Wait until the
  backup appears under **Completed recovery points**.

## Request the right file

### ChatGPT

On the web, open your profile and choose **Settings → Data controls → Export
data → Export**. Confirm the request. When notified, sign in to the same
account and download the ZIP promptly. If the option is unavailable, check
[OpenAI's export instructions and account eligibility](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data).

There is no separate JSON switch. The ZIP includes conversation JSON and
other account data. JARVIS reads conversations with a `mapping` of message
nodes, preserving roles, dates when available and branch information. You
can also import a compatible conversation JSON file alone. A readable HTML
copy can supply text but loses the structured speaker information.

### Instagram

[Meta supports separate exports for each profile](https://about.fb.com/news/2023/10/manage-your-information-across-apps/).
Request each account separately so you can verify who wrote what.

1. In the app open **Profile → Menu**. On the web start at **More → Settings**.
   Look for **Accounts Center** or **Meta Account**, then **Your information
   and permissions**.
2. Choose **Export your information → Create export**. Select the Instagram
   profile, continue and choose **Export to device**.
3. Customize the information. Select **Messages** and, if wanted for identity
   checks, profile information. Pick your date range and set **Format** to
   **JSON**. Save the choices and select **Start export**. Labels can vary by
   app version. See [Instagram's export guide](https://help.instagram.com/181231772500920)
   and [available categories](https://help.instagram.com/6947552812036899/).
4. When ready, download every relevant ZIP part. Keep the original filenames
   and internal folders. JARVIS uses the word `instagram` in the filename or
   member path to distinguish Instagram from other Meta conversations.

A thread can include messages from you and other people. JARVIS reads the
`messages` array, each `sender_name`, available timestamps, text and attachment
references. A display name can differ from a username.

**Facebook and Messenger.** Use the [Facebook export controls](https://www.facebook.com/help/212802592074644)
with the Facebook profile selected separately. Choose messages, a date range
and JSON where available. For missing encrypted chats, consult
[Messenger's separate download instructions](https://www.facebook.com/help/messenger-app/677912386869109).
JARVIS recognizes compatible Meta message JSON. Other layouts may yield only
generic records, so verify the senders and dates before relying on them.

### GitHub

Open the profile menu and choose **Settings → Account → Export account data**.
Choose **Start export** or **New export**. Follow the email from GitHub and
save the `.tar.gz` file intact. GitHub packages account and repository metadata
automatically. There is no JSON selector.
[GitHub explains the account archive and how to revoke its download link](https://docs.github.com/en/get-started/archiving-your-github-personal-account-and-public-repositories/requesting-an-archive-of-your-personal-accounts-data).

JARVIS reads recognized GitHub JSON. If the archive includes supported bare
Git repositories, it can index readable files from the current snapshot
(`HEAD`). Earlier revisions and other branches stay in the original. Check
the report for skipped repositories. Contributors can include other people.

### Other files

JARVIS also handles generic JSON, CSV and TSV with headers, plain text,
Markdown, supported source code, visible HTML text and PDFs with readable
text. Generic records may lack sender and thread information. New inbox scans
skip recognized images. Audio and video can appear as attachment metadata.

## Import and check the result

1. In **Library → Inbox organizer → Background processing**, choose **Off ·
   ingest only** under **Automatic moves** and save to keep files in place.
   This setting still allows indexing.
2. Put the finished file into `~/JarvisInbox` or use **Library → Imports →
   Upload to inbox**. Leave ZIP and TAR archives packed. For a long copy,
   use a temporary filename ending in `.part` and remove that suffix after
   completion. JARVIS uses SHA-256 to recognize identical inputs.
3. Under **Imports → Import history and reports**, open **View import report**.
   In **Inbox organizer**, find the archive in **File manifest** and select
   **Check archive contents**. In **Search**, open a familiar record and
   verify its date, author, role and source. A record can refer to an
   attachment, so the record total alone cannot establish coverage.

| What you see | What to do |
| --- | --- |
| Complete | Spot-check expected conversations or files. Skipped images and private folders can be intentional. |
| Partial | Read the member warnings. An oversized text file may be retained as an attachment with only its metadata searchable. Other records may already be available. |
| Error or interrupted | Check free space, permissions and download integrity. Once the cause is fixed, use **Retry import** on the retained original. Supply a fresh download separately if the original is corrupt. |
| Unsafe archive path, link or expansion warning | Leave the archive packed. Request a fresh or narrower export from the source. Keep safety checks enabled. |
| Nothing appears | Verify the displayed inbox path and watcher status. Check that copying finished and the input is a regular, visible file. Try **Scan inbox now**. |

To organize files later, choose **Preview inbox sorting**, review destinations
and use **Apply selected moves**. **Undo batch moves** restores eligible paths.

## Decide what JARVIS should remember or learn

- **Check identity.** In **Library → Instagram people → Check sender coverage**,
  open a transcript. Use **Memory → Accounts → This is me** only for a
  verified sender. This applies across matching labels on that platform.
  Leave ambiguous names and “Instagram User” unconfirmed. Correct a mistake
  with **This isn’t me**. ChatGPT's `user` role can include pasted material.
- **Approve facts separately.** In **Memory → Review queue**, check the source
  quote and date before saving. You can stop here and use search across chats.
- **Training is optional.** Importing alone leaves model weights unchanged.
  In **Learning**, use **Learn from your inbox** for dated statements or
  **Find writing-style examples** for replies. Only your approved replies
  serve as style targets. The preceding message provides context, so check
  both sides before choosing **Approve selected replies**. Select the exact
  **Training model**, check **Review training dataset** and start a local
  trial only when ready. Idle training requires a separate opt-in. Compare
  the trial before activating it.

## Move a file out or withdraw consent

Wait for processing to finish. Verify the report and a private backup before
moving the inbox copy elsewhere. **Moving it out or undoing a sort leaves the
preserved original and searchable records in JARVIS.** There is no complete
per-archive erase control in this version. Avoid deleting managed files by
hand. To review a pre-import backup, follow **Settings → Recovery → Restore
safely**. Restore into a new directory with automatic watching disabled. This
creates a separate copy and leaves the running library unchanged. Keep the
unwanted export outside the watched folder.

To remove a saved fact use **Memory → Approved facts → Delete**. For training,
disable any pending plan and use **Learning → Reviewed examples → Remove review**
to withdraw an example from future selections. For an active Qwen adapter,
**Use base Qwen** switches back to the original model. Existing chat excerpts,
exported datasets, adapters and backups can still contain the information.
