# Add a Linux PC to JARVIS

Choose **PCs → Add PC** where you’re working. On a narrow screen look for
the computer icon beside **Load**. In Agents, Compute or Model Chat choose
**PC roles → Add PC**. On Home choose **Add PC**. If the PC is already
listed, use its existing controls. Each kit grants a single job.

## What should the other PC do?

| Choose in Add PC | What the PC needs | What the connection test sends | Run on the other PC |
| --- | --- | --- | --- |
| [Test a PC](deploy/QUICK_PC.md) | No model or GPU | A request for hardware readings | `python3 -I jarvis-helper.zip` |
| [Check documents](deploy/QUICK_DOCS.md) | An ordinary account for checking text | Three lines of fictional text | `python3 -I jarvis-docs-helper.zip` |
| [Run an AI model](deploy/QUICK_AI.md) | A supported model already on disk | A model health check | `python3 -I jarvis-ai-helper.zip` |

If you're unsure, try **Test a PC** first. It needs no model or GPU.
For useful work on a CPU-only computer, **Check documents** can run alongside
other services. Each helper uses its own RAM. Pairing keeps your existing
services intact and leaves the laptop’s model size and context unchanged.

## What you need

- Two Linux computers on a trusted private IPv4 network. The main computer
  needs the OpenSSH client. The other needs OpenSSH Server on port 22 with an
  ED25519 host key and Python 3.11 or newer at `/usr/bin/python3`.
- An ordinary Linux account on the other PC. Use a different login for each
  role. Keep your existing administrator login separate. Run the installer
  without `sudo`. Keep firewall and router settings unchanged.
- For AI, a dedicated non-admin account, systemd user services, a trusted
  `llama-server` executable and a supported model already on the other PC.
  Check [which files and model profile match](deploy/QUICK_AI.md) before
  starting. For a compression benchmark, use a systemd user session, at
  least four logical CPUs and a readable CPU temperature.

## Connect in three steps

1. **On the main computer**, select a job, name the PC and choose how long
   to allow it. For AI, also select the model already on the other PC.
   Choose **Create setup kit → Download setup kit**. The ZIP contains a
   temporary invitation, a public key and setup files. The private key
   stays on the main computer. Pairing must finish by the displayed
   deadline, within 24 hours. Access begins counting down when you create
   the kit.
2. **On the other PC**, put the latest ZIP in a new private folder under
   your home directory. Open a terminal in that folder. Use the displayed
   command or **Copy command**. If the browser renamed the download, check
   the filename first. Use only the kit you just created and transferred
   privately. The ZIP runs code as your user. Run it without sudo.
   JARVIS creates a fresh `JARVIS-setup-…` folder and starts the installer
   for the job you chose. Keep the terminal open.
   Compare **Laptop key** with **This computer’s key** in JARVIS. Check the
   login and private address. For documents, also compare the main PC's IP.
   Stop if anything differs. Type **INSTALL** for AI or **ALLOW** for
   the other roles only when everything matches. The installer backs up
   SSH authorizations and adds a restricted key with an expiry. Save
   the new setup folder for removal.
3. **Back on the main computer**, transfer only `jarvis-pair.json` from
   the helper. Select **Choose pairing file**. If you closed the dialog,
   use **Add PC → I have a pairing file**. Verify the account, address and
   **helper host key** against the other PC’s screen. This second fingerprint
   identifies the other computer. Confirm the match and select **Connect
   and test**. After success, delete both copies of `jarvis-pair.json`.

Treat both the ZIP and the pairing file as private. Keep them out of chat,
the inbox, shared folders and Git repositories. The pairing file contains
the login name and network address and can carry a temporary permission.

### Walk through your first pairing

For a first check, choose **Test a PC**, name it **Workshop**, and pick
one day. Copy your new `jarvis-helper.zip` to the helper, open a terminal
beside the file, and run `python3 -I jarvis-helper.zip`. The launcher
prints the new setup folder. Look there for `jarvis-pair.json` after you
confirm. Bring that file back privately.

If you closed the dialog, reopen **Add PC**. **Finish setup** appears
above the choices. Find **Workshop**, click **Choose pairing file** and
select the JSON file. The key shown now belongs to Workshop. Check it
against **Helper host key** in the terminal. After **Connect and test**,
open **My PCs** and look for the named computer. A successful hardware
check does not start a benchmark or an AI model.

If the ZIP is older or you want to read the installer first, extract it
into an empty private folder. In that folder run `python3 -I quick_pc.py`
for hardware, `python3 -I quick_docs.py` for documents or
`python3 -I quick_ai.py` for AI. Use one setup method per kit. Never
run an invitation received from an unknown computer.

## Try one small task

- **AI** — In **Agents**, choose **One remote agent**, select the new PC
  by name, enter “What is 17 + 25?” and choose **Run task**. Verify that
  the answer is 42. The worker sees tasks you
  send it. A successful connection alone says nothing about model quality.
- **Documents** — Put a text file containing three lines, `Cedar`, `Birch`,
  `Cedar`, in your workspace. In **Compute → Document checks**, enter its
  relative path, select the PC under **Run on** and choose **Preview check**.
  Verify the destination and select **Send to** that PC. Expect one repeated
  line. The helper receives the entire approved file in memory. Only send
  documents you trust that PC to handle.
- **Compute** — In **Compute → Offline benchmark**, choose the PC, select
  **Compression**, choose two CPU threads and select **Queue test**.
  A 15-second test measures compression throughput. Pairing alone starts
  no benchmark. This kit does not grant mining or general command access.

## Pause, change roles or remove a PC

**My PCs** shows the laptop model and eligible remote controls. **Pause**
blocks new tasks. A paused worker can still hold its model in RAM. Use
**Stop AI** or **Unload AI** when available to release that memory. On a
machine configured for dedicated switching, **Unload AI** returns the PC
to Compute and **Load AI** brings the model back. Pausing Compute alone
leaves its reservation in place.

Add PC creates one independent permission per kit. It does not install the
extra service controls required for dedicated switching. For a one-role
helper, retire the old kit and use a new one to change jobs. A second,
separate account is also possible. To pause a document checker, use
**Add PC → Manage paired PCs → Pause document checks**.

To retire a kit, wait for current work to finish and pause it. On the
helper, open the saved setup folder and run the extracted script with
`--remove`. Use `python3 -I quick_pc.py --remove` for hardware,
`python3 -I quick_ai.py --remove` for AI or `python3 -I quick_docs.py --remove`
for documents. The ZIP itself is for setup only. Confirm with **REMOVE**. On the main computer,
choose **Add PC → Manage paired PCs → Forget this PC → Forget connection**.
Forgetting removes the main computer’s key and registration. The helper
command revokes that key on the other PC. Manually installed workers keep
their existing removal procedure.

## If something interrupts pairing

| What happened | What to do |
| --- | --- |
| You closed setup before downloading | Reopen **Add PC → Finish setup** and select **Get kit again** for that PC. The key and deadline stay the same. |
| You already ran the installer | Use **I have a pairing file**. Avoid running the installer again. |
| A fingerprint or address differs | Stop. Verify both machines and the original kit before retrying. A document kit also requires the original main computer’s LAN address. |
| A permission expired | Revoke any installation on the helper first, forget the old connection if listed, then make a new kit. |
| Remote access is paused | Check **Security → This PC → Resume remote AI**. For Compute and document checks, also check **Compute → Allow Compute again**. |
| The PC is busy or offline | Let its current work finish. Check its local address, clock, SSH service and user session. Choose **My PCs → Refresh**. |

## How the setup works

The helper uses [Python's executable ZIP format](https://docs.python.org/3/library/zipapp.html)
and [isolated mode](https://docs.python.org/3/using/cmdline.html#cmdoption-I).
The launcher checks member names, file types and size limits before
extracting files. Python runs the ZIP entry point first, so these checks
cannot authenticate the download. Use the original ZIP from your own hub.
A stale copy or an untrusted download should never be run.

The helper handles a specific job through SSH. The main computer keeps the
private key. A pending setup can be recovered without copying private keys or
sharing an administrator password. Confirm the host on both computers.
If the server key changes, check the PC directly before replacing the
registration. Leave SSH host verification enabled.

The design takes three ideas from existing tools.

- [VS Code Remote SSH](https://code.visualstudio.com/docs/remote/ssh)
  and [Zed's SSH transport](https://github.com/zed-industries/zed/blob/main/crates/remote/src/transport/ssh.rs)
  provide examples of returning to a known host. JARVIS shows unfinished
  invitations first and keeps the original key and expiry when you resume.
- [Syncthing's device editor](https://github.com/syncthing/syncthing/blob/main/gui/default/syncthing/device/editDeviceModalView.html)
  and [pairing guide](https://docs.syncthing.net/intro/getting-started.html)
  illustrate step-by-step identity checks. JARVIS labels the two keys separately.
- [OpenSSH client settings](https://manpages.ubuntu.com/manpages/noble/en/man5/ssh_config.5.html)
  describe host verification. JARVIS checks the approved identity before
  accepting a connection. The pairing wizard needs no network-wide scan.
