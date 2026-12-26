# Optional public research PC

The laptop can ask one trusted PC to collect public sources for JARVIS and Model Chat. In **Compute → Web research**, choose **Automatic** for wider searches, **Prefer research PC** for all eligible searches or **Laptop only** to stop offloading. **Check connection** makes one health request. No web query or model generation is needed for that check. The controls appear when the host service opts in.

## How it works

The client in [research_node.py](../../src/jarvis/research_node.py) opens an SSH connection to one configured private IPv4 address with one pinned Ed25519 host key. It passes a single bounded JSON request on standard input. The operations are health, public search and public page research. The worker never starts a model. Each process exits after its reply. There is no new listening port or persistent page cache.

The client checks URLs, request and response sizes, source counts and direct links. It rebuilds the evidence header, statistics and citations on the host. Treat all web excerpts as untrusted. The research request carries the public query, which can include direct public links, and numeric budgets. It does not include a separate chat history, Inbox, credentials or file payload. Public providers see search terms and page requests. Operating systems and SSH may record connection events.

An unavailable, busy or invalid worker leaves the host free to search locally. Page research reserves some time for fallback. A cancelled question stays cancelled. A paused remote connection or stopped Compute prevents new research dispatch. Local public web searches can still run. Use the chat's web setting to disable web searches.

## Optional documentation index

Install the [reference index](../doc_index/README.md) and its [systemd service](../doc_index/jarvis-doc-index.service) to answer eligible Python questions from a selected version of the official manual. When installed, the reader calls its private Unix socket and validates returned passages. A disabled, expired, unavailable or unmatched index falls through to ordinary research. Queries and answers never update the manuals.

## Deployment reference

This optional setup requires an existing trusted SSH connection, Linux with systemd and Python 3 on the research PC. The following describes the installed configuration. Credentials and hardware-specific provisioning are kept outside the source tree.

1. Use a separate unprivileged system account named `jarvis-research` with a locked password, no sudo and a root-owned home. Place this directory's `login.sh` (rename it to `login`) and `worker.py` plus `src/jarvis/{web_search,web_research,page_read}.py` in `/opt/jarvis-research`. Create empty `slot0.lock` and `slot1.lock` there. Root owns the directory, files and locks. Set the directory and `login` to 0755 and other files to 0644. Keep these modules in sync when updating the reader.
2. Limit the dedicated public key to the controller's trusted LAN address with `restrict,from="<controller-ip>",command="/opt/jarvis-research/login"` in the account's root-owned authorized keys. Verify the server host key independently. See [OpenSSH authorized key options](https://man.openbsd.org/sshd.8#AUTHORIZED_KEYS_FILE_FORMAT).
3. In the account's `user-<uid>.slice` set `MemoryHigh=768M`, `MemoryMax=1G`, `MemorySwapMax=0`, `TasksMax=80`, `CPUQuota=250%` and `CPUWeight=25`. Check that an SSH job actually runs in this slice. See [systemd resource controls](https://www.freedesktop.org/software/systemd/man/latest/systemd.resource-control.html).
4. The laptop user owns `~/.config/jarvis/research/` with mode 0700. Its `node.json` contains only `{"enabled":true,"host":"<private-ipv4>","user":"jarvis-research"}`. Save the dedicated private key as `id_ed25519` and a single verified pin as `jarvis-research ssh-ed25519 <public-key>` in `known_hosts`. Keep these files private with mode 0600. Never copy the private key to the research PC. Set `mode` to exactly `auto`, `all` or `local` without a newline. An absent or unknown value selects local search.
5. Set `JARVIS_RESEARCH_NODE=1` only in the intended laptop services. The installed user services use separate `70-research-worker.conf` overrides. Apply service changes between sessions. Verify the connection and try two public links. Check that an unavailable worker leaves the laptop usable.

## Disable or remove

Select **Laptop only** to change routing immediately. For permanent removal, disable the dedicated key on the research PC and remove only the research overrides from the host services. Reload the user service manager and restart the affected services when idle. After confirming local search, retire the dedicated account, slice configuration and key material if no longer needed. The guest site and either model can remain installed.

See the [release notes](../../RELEASE_3_2.md).
