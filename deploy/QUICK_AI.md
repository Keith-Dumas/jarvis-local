# Add one AI computer

**Quick start with a new 3.3 kit**

In a private folder on the helper, run `python3 -I jarvis-ai-helper.zip` on the original trusted ZIP. It creates a new folder and starts this installer. Follow the identity checks below. Keep the new folder for removal. The extraction instructions below are an alternative for manual setup. Use only one method.

Use this kit on an unused Linux account with an existing model. The laptop
keeps your library and tools. The helper receives the tasks you send it and can
hold its own model in memory. Pairing works on a trusted private IPv4 network.

## Before you begin

- Create a dedicated, unprivileged helper login with OpenSSH, Python 3.11 or
  newer and a working systemd user session. Keep separate maintenance access.
  Use an ordinary private `~/.ssh/authorized_keys` file with no concurrent edits.
  The installer can create this file when missing. It never changes sshd settings.
- Have a trusted, self-contained Linux `llama-server` executable and the model
  files for your selected profile on that computer. Check your build's SHA-256
  beforehand. The kit contains no model, runtime, private key or login password.
  It does not download software. The Linux source includes the model references,
  runtime build steps and checksums in `deploy/agents/README.md`.
- Use a separate account for Compute. This kit grants only an expiring text
  worker role. It cannot convert an existing server, switch a dedicated
  Compute service or add its memory to the laptop's model.

## Choose the same files as the profile you selected

| Profile | Required input | Target |
| --- | --- | --- |
| tiny2 or tiny4 | Qwen3.5 2B or 4B Heretic Q4_K_M plus the publisher's SHA-256 | CPU |
| cpu or nine | Qwen3.5 9B Q4 plus the publisher's SHA-256 | CPU for cpu, CUDA for nine |
| horizon | IFM K2 Horizon 3.7B Q4_K_M | CPU |
| horizon-heretic or horizon7-heretic | Matching K2 Heretic Q4_K_M and the verified IFM horizon.jinja | CPU |
| gemma12-heretic | Gemma 4 12B Heretic Q4_K_M | CPU |
| cascade30-heretic | Experimental Nemotron Cascade 3 30B A3B Heretic Q4_0_L | CPU |
| qwen4-35-iq4-cpu | SC117 UD-IQ4_XS first shard and matching IQ4_NL file | CPU |
| qwen4-35-iq3 | SC117 GSQ-RCO IQ3_S first shard and matching IQ4_NL file | CUDA |

All rows after the first two use fixed checksums from the worker guide.
Allow space for private copies. Preflight checks the CPU, available RAM,
storage and GPU driver for the selected profile. Test GPU usage separately
during a reply if you chose a CUDA profile.

## Connect

1. Transfer the original ZIP privately to the helper. Extract it to a new,
   writable local folder. Trust only a kit from your own JARVIS installation.
2. In that folder run `python3 -I quick_ai.py`. Select the local network address
   if prompted. Compare the laptop fingerprint with the one JARVIS displayed.
   Stop on a mismatch.
3. Enter absolute paths to your files, without quotation marks. Compare the
   displayed runtime digest with your verified build. Type **INSTALL** when
   the details match. The installer checks the model files, starts one
   memory-limited user service, tests its private socket, backs up your SSH
   file and adds one restricted, expiring key. It leaves other logins intact.
4. Return only **jarvis-pair.json** to the laptop. Open the same setup panel
   and preview the file. Compare the helper's fingerprint with the one on
   its screen before confirming. The laptop checks only the selected host.
   The pairing window lasts up to 24 hours. The worker expires on the
   original date, even if the pairing file is used later.
5. Choose the PC in Agents and send a simple question. The health check
   verifies the worker profile and expiry. It cannot measure answer quality.
   The default slot has 8,192 context tokens. The service runs in the helper's
   user session. If it stopped after logout, sign in to that account and run
   `systemctl --user start jarvis-agent.service`.

## Remove

Pause the helper on the laptop, wait for tasks to finish and choose
**Add PC → Manage paired PCs → Forget this PC → Forget connection**.
That removes only the laptop's local registration and key. On the helper,
from the same extracted kit, run `python3 -I quick_ai.py --remove` and type
**REMOVE**. It checks that the installation belongs to this kit, stops the
service, removes its authorization and moves the files into a private backup.
Your original model files stay where they were. Keep the original kit until
the worker is retired. If you changed the service or worker credentials,
follow the manual retirement instructions in the worker guide.
