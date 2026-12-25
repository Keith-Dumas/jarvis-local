# Give JARVIS a document checker PC

Use **Compute → Document checks** on the laptop first. Enter the relative
path of a UTF-8 file in the workspace and choose **Preview check**. A local
run needs no other PC. Try two identical lines in a disposable TXT file.

A spare Linux PC can do the counting and compression trial for one approved
file at a time. It needs Python 3.11+, OpenSSH and a trusted private network.
No model, GPU, background service or additional listening port is needed.
On a new Ubuntu Server installation, select **Install OpenSSH server** and
connect Ethernet. Keep the installer account for maintenance. Run the
worker under an ordinary account without administrator rights.

At the worker console, check the login, private address, Python version and
SSH host key fingerprint before pairing. Compare the fingerprint with the
one shown by SSH on the laptop. Keep passwords and private keys local.

```bash
whoami
hostname -I
/usr/bin/python3 --version
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

**Sharing a file sends the entire selected document to the chosen PC.**
Preview stays on the laptop. Check the name, destination, size and digest
before confirming. The worker receives bytes, format, digest and authorization.
It returns counts, SHA-256 and estimated zlib size. It runs in memory and
writes no document, result or model file. A worker's operator can still
access its memory. Use only computers you trust. Small jobs can be faster on
the laptop because an offloaded check also transfers the file.

## 1. Prepare a separate key on the laptop

Run the Bash blocks below in order, keeping a private terminal on each PC.
Stop on any error. Use an ordinary non-admin worker account with an existing
working SSH login. Keep an independent maintenance session open. Confirm the
worker's SSH host key fingerprint at its console and verify the laptop's
normal SSH client recognizes that host at its private IPv4 address. Never
disable host-key checks. Check the clocks and use stable LAN addresses.

Use a **fresh key** for this worker only. Never reuse a normal login key or
a key from Agents, Compute benchmarks or mining. Select a separate ID. The
example uses `desk`. Run from a trusted JARVIS source checkout.

```bash
set -euo pipefail
umask 077
peer=desk
read -rp 'Worker user@private-IPv4: ' target
read -rp 'Laptop private IPv4 as seen by the worker: ' hub_ip
read -rp 'End in UTC (YYYY-MM-DDTHH:MM:SSZ): ' until_utc
stage=$(mktemp -d "$HOME/.local/share/jarvis-document.XXXXXXXX")
printf 'Private staging directory: %s\n' "$stage"
ssh-keygen -q -t ed25519 -N '' -C "jarvis-utility-$peer" -f "$stage/key"
python3 -I deploy/utilities/prepare.py --id "$peer" --label 'Desk PC' \
  --target "$target" --hub-ip "$hub_ip" --until "$until_utc" \
  --public-key "$stage/key.pub" --out "$stage/kit"
ssh-keygen -lf "$stage/key.pub"
sha256sum "$stage/kit/worker/SHA256SUMS"
```

The kit copies the standalone `src/jarvis/document_audit.py` used locally,
`deploy/utilities/worker.py` and the key comparison helper from
`deploy/agents/check_key.py`. The new permit and `device.json` share a random
token. Protect the entire staging folder. Transfer **only the worker/
subdirectory** to a fresh private location under the intended account on
the worker using the verified maintenance connection. Keep the private key
and registration on the laptop. The utility key cannot install the kit.

## 2. Verify and authorize on the worker

The commands below assume a conventional `~/.ssh/authorized_keys` file
owned by the worker account. Stop if SSH access is centrally managed or a
previous utility installation is present. Do not replace any existing worker.
On a fresh account with a verified maintenance login and standard local
key files, create only missing paths as the worker user.

```bash
set -euo pipefail
umask 077
if [[ ! -e "$HOME/.ssh" ]]; then mkdir -m 700 "$HOME/.ssh"; fi
[[ -d "$HOME/.ssh" && -O "$HOME/.ssh" && ! -L "$HOME/.ssh" ]]
[[ ! -L "$HOME/.ssh/authorized_keys" ]]
if [[ ! -e "$HOME/.ssh/authorized_keys" ]]; then
  ( set -C; : > "$HOME/.ssh/authorized_keys" )
fi
[[ -f "$HOME/.ssh/authorized_keys" && -O "$HOME/.ssh/authorized_keys" ]]
```

Compare the manifest SHA-256 from the laptop over a trusted channel.
The next block checks it **before** using the helper. It creates a backup
and verifies that only the exact restricted line is added. A key already
present in this account, even under another command, fails verification.

```bash
set -euo pipefail
umask 077
read -rp 'Absolute path of the transferred worker directory: ' kit
read -rp 'Verified SHA-256 of SHA256SUMS from laptop: ' digest
[[ "$kit" = /* && "$digest" =~ ^[0-9a-f]{64}$ ]]
(cd "$kit" && printf '%s  SHA256SUMS\n' "$digest" | sha256sum -c - && sha256sum -c SHA256SUMS)
[[ -d "$HOME/.ssh" && -O "$HOME/.ssh" && ! -L "$HOME/.ssh" ]]
keys="$HOME/.ssh/authorized_keys"
[[ -f "$keys" && -O "$keys" && ! -L "$keys" && $(stat -c %h "$keys") == 1 ]]
root="$HOME/.local/share/jarvis-utilities"
[[ ! -e "$root" && ! -L "$root" ]]
backup=$(mktemp -d "$HOME/.ssh/before-document-checks.XXXXXXXX")
printf 'Private authorization backup: %s\n' "$backup"
cp -- "$keys" "$backup/original"
cat "$backup/original" "$kit/authorized_key" > "$backup/candidate"
python3 -I "$kit/check_key.py" "$backup/original" "$backup/candidate" "$kit/authorized_key"
cat "$kit/authorized_key"
```

Inspect the printed line. It must include `restrict`, the laptop's exact
`from` address, UTC `expiry-time`, and the forced
`/usr/bin/python3 -I -B -S` invocation of the utility `worker.py`. If the
old keys file lacks a trailing newline, the comparison stops. Resolve that
separately before preparing another candidate. After reviewing the line,
install it as the worker user. No changes to the SSH daemon are needed.

```bash
mkdir -p "$HOME/.local/share"
mkdir -m 700 "$root"
install -m 600 "$kit/worker.py" "$kit/document_audit.py" "$kit/permit.json" "$root/"
install -m 600 "$kit/authorized_key" "$kit/check_key.py" "$backup/"
chmod 600 "$backup/candidate"
cmp "$keys" "$backup/original"
mv -T "$backup/candidate" "$keys"
python3 -I "$backup/check_key.py" "$backup/original" "$keys" "$backup/authorized_key"
```

Verify your normal maintenance login independently before closing the
original session. Retain the backup path. Remove any extra transferred copy
of the kit once verified. It contains a secret permit.

## 3. Register on the laptop

Run in the original laptop terminal. If JARVIS uses a custom data location,
adjust the first line to that directory. This creates a separate
`utilities/devices` registration. The app checks its permissions before use.

```bash
jarvis_home=$HOME/.local/share/jarvis
registry="$jarvis_home/utilities"
mkdir -p -m 700 "$registry" "$registry/devices"
for folder in "$registry" "$registry/devices"; do
  [[ -O "$folder" && ! -L "$folder" && $(stat -c %a "$folder") == 700 ]]
done
device="$registry/devices/$peer"
mkdir -m 700 "$device"
install -m 600 "$stage/key" "$device/key"
install -m 600 "$stage/kit/device.json" "$device/device.json"
```

Choose **Compute → Document checks → Check status**. This reads local
registrations and permissions. The first remote check tests connectivity.
If Compute is stopped, laptop checks still work. Choose **Allow Compute
again** only when ready to re-enable Compute across the hub. This starts
no job by itself. A blocked worker can also reflect paused remote access,
local isolation, a read-only policy, dedicated Compute, or a conflicting
SSH route.

Under **Run on**, select the PC, preview the same synthetic file as on
the laptop, check the recipient and confirm the transfer. Compare the
two reports. A change to this worker's route invalidates its preview.
If the worker's IP changes, follow
[Move a registered PC to Wi-Fi](../../AGENT_CLIENT.md#move-a-registered-pc-to-wi-fi)
to verify its original host key and update the private SSH route. Never
register another worker at either address of a routed PC. If the laptop's
source IP changes or the grant expires, retire and re-enroll the worker.
The SSH authorization and permit both bind the laptop's source IP.

The checker accepts TXT, Markdown, CSV and JSONL. It allows 16 MiB, 100,000
lines and 256 KiB per line. It has a 30-second wall-clock deadline including
input, 20 CPU seconds and a 384 MiB address-space ceiling. Only one job runs
per installed worker. Malformed input, an expired or withdrawn permit, or a
failed transfer produces no report. A cancellation cannot recall transmitted
bytes. A JSONL example count only checks structure. No training or import
starts. A checksum validates the file identity. Counts remain claims by the
selected worker.

## 4. Pause and retire

On the laptop, stop any current check and wait for completion. Create a
private `paused` marker inside the relevant device directory to prevent
future jobs. Keep the enrollment and its ID private.

```bash
( set -C; umask 077; : > "$device/paused" )
```

For permanent retirement, use the maintenance login on the worker.
Keep a separate tested session open. Set `backup` to the authorization
backup directory from step 2. The revocation below retains later edits to
other keys and refuses a missing, duplicated or changed grant.

```bash
set -euo pipefail
umask 077
read -rp 'Private authorization backup directory from setup: ' backup
keys="$HOME/.ssh/authorized_keys"
root="$HOME/.local/share/jarvis-utilities"
[[ -f "$keys" && -O "$keys" && ! -L "$keys" && $(stat -c %h "$keys") == 1 ]]
before=$(mktemp -d "$HOME/.ssh/retire-document-checks.XXXXXXXX")
cp -- "$keys" "$before/original"
# Exit 1 means the worker was the only key. The verifier below checks the exact change.
grep -Fvx -f "$backup/authorized_key" "$before/original" > "$before/candidate" || [[ $? == 1 ]]
python3 -I "$backup/check_key.py" "$before/candidate" "$before/original" "$backup/authorized_key"
cmp "$keys" "$before/original"
mv -T "$before/candidate" "$keys"
mv -T "$root" "$before/retired-worker"
```

Confirm ordinary maintenance access, then remove the retired permit, the
matching registration folder and the original private staging kit with its
dedicated key. Keep unrelated keys and files untouched. A new deployment
uses a fresh key and token. No running service needs to be disabled.
