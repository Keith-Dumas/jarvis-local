# Add or retire an independent JARVIS worker

The laptop stays in charge. A registered PC can answer a selected prompt on
its own or review a laptop draft. Keep workspace actions off during setup. The
offline kit builds a paused registration. It never connects, installs software,
edits SSH settings or starts a service. Workers need no access to the library
or inbox, and expose no model server port.

## Before you start

Complete the [Linux installation](../../GETTING_STARTED.md) on the computer
running JARVIS. The app installer is separate from this optional worker kit.
Keep the application, inbox, library and client credentials on the main
computer. A PC needs its own runtime and compatible weights. A phone uses the
[foreground iPhone connection](../../PHONE_AGENT.md) instead of this kit.

Use the main computer's **Agents → Manage PCs** screen to check and enable
a registration after setup. The app reads local registrations without
scanning the network. Start with **One remote agent** to test only the PC.
You can also use the [local coding client](../../AGENT_CLIENT.md).

## Choose the worker profile

| Stage with | Worker requirements | Model and roles |
| --- | --- | --- |
| `--profile cpu` (default) | Linux CPU build, zero GPU layers | Qwen3.5 9B Q4 CPU, review and reasoning |
| `--profile nine` | NVIDIA GPU, compatible driver and CUDA build | Qwen3.5 9B Q4, review, reasoning and coding |

The updated worker bridge can request an exact input count from the local
llama.cpp server in one request. When that endpoint is unavailable it falls
back to applying the chat template and tokenizing the result. A malformed
count stops the request. Updating the laptop alone leaves existing PC
installations unchanged. The usual kit installation includes this change.

Both use `models/nine.gguf`, six inference threads and one 8,192-token slot.
The bridge advertises the window during health checks. If a request might
overflow, the local model counts the formatted prompt and reserves 32 more
tokens before setting the reply limit. The laptop also budgets for elapsed
time and measured speed. A bridge without this capability remains limited
to 1,536 reply tokens. The kit limits CPU time to three cores, sets memory
high at 11 GiB and hard-limits host memory to 14 GiB with service swap disabled.
These limits do not cap VRAM. The `nine` profile requests full offload to CUDA0
with automatic fitting off. Check available VRAM for both weights and context.
Use `cpu` when unsure. The registration and worker must use the same profile.

## 1. Confirm the machine and check resources

- Agree on a private IPv4 address, non-admin Linux account, dates and authorized
  tasks. Use one dedicated account per worker, with a separate ordinary maintenance
  login that you can verify. Do not reuse a login key as the worker key.
- Compare the host's Ed25519 fingerprint at its physical console
  (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`) with the laptop's SSH
  prompt for **that exact IP**. Trust it only after a match. Keep strict host key
  checking on afterwards. Stop on a mismatch. No address guessing or discovery scan.
- Verify both clocks in UTC. Keep a maintenance session open through any key edit.
  Confirm a second normal login works. Use an existing OpenSSH configuration
  supporting `restrict`, forced commands and UTC `expiry-time`. Pause for approval
  if administrative setup is needed. Never weaken the server configuration.
- Copy just `preflight.py` to the trusted PC. Run `python3 -I preflight.py` there
  as the worker user. It reads CPU flags shared by all listed processors, available
  threads, host RAM, free space near the install location, and PCI display drivers.
  Exit 1 means review the warnings. The 12 GiB RAM and storage margins are initial
  estimates. Check any tighter cgroup limits, disk quota and separate build space.
  A listed display driver says nothing about measured inference acceleration.

## 2. Stage on the laptop

Run Bash blocks in order in a private shell for each host. Stop on any error.
Choose a different lowercase ID for each worker, up to eight registered PCs.
The registry path below is the default. Use the active JARVIS data directory if
customized. Check the agent list for duplicate targets before creating a key.

```bash
set -euo pipefail
umask 077
# Run from the project root.
peer=worker1
profile=cpu  # Set to nine for a verified NVIDIA worker.
read -rp 'Verified user@private-IPv4: ' target
read -rp 'Agreed end in UTC (YYYY-MM-DDTHH:MM:SSZ): ' until_utc
registry="$HOME/.local/share/jarvis/agents.d"
mkdir -p -m 700 "$registry"
[[ -O "$registry" && ! -L "$registry" && $(stat -c %a "$registry") == 700 ]]
for part in json key; do
  [[ ! -e "$registry/$peer.$part" && ! -L "$registry/$peer.$part" ]]
done
stage=$(mktemp -d "$HOME/.local/share/jarvis-worker.XXXXXXXX")
printf 'Keep this private staging directory for retirement: %s\n' "$stage"
ssh-keygen -q -t ed25519 -N '' -C "jarvis-$peer" -f "$stage/$peer.key"
python3 -I deploy/agents/prepare.py --id "$peer" --profile "$profile" --target "$target" \
  --until "$until_utc" --public-key "$stage/$peer.key.pub" --out "$stage/kit"
ssh-keygen -lf "$stage/$peer.key.pub"
sha256sum "$stage/kit/worker/SHA256SUMS"
```

The unattended key stays private on the laptop. Compare its fingerprint against
`kit/deployment.manifest.json`. Send **only `kit/worker/`** over the verified
maintenance connection to a fresh, private worker folder. Keep the prepared
`$peer.json`, key, and manifest on the laptop. Only the registration belongs in
`agents.d` alongside its dedicated private key. Never copy the entire kit there.

Record the host fingerprint, actual staging paths, installed hashes, backups,
expiration and unit state in the private manifest as you complete each step.
Change `planned` to `installed` only after verification. Remove any unused
entries. Record only changes made for this worker. Reuse an existing deployment
after checking identity and hashes. A rerun against an existing path stops safely.

## 3. Install privately on the worker

Check the transferred `SHA256SUMS` digest against the laptop, then check the
payload. Use a Linux-compatible `llama-server` built for this worker. The old
RPC script builds a different executable. The reference llama.cpp b12977 source
archive had SHA-256
`1c4ba891dd2411e1f09cf1b3c914439a272a0aaffd13f7314a1e1aea1b1e2f8d`.
Verify the source and tools before building. From the source directory, use a
fresh build directory. For `nine`, set `cuda=ON` below and verify that the
CUDA toolkit supports your GPU. Confirm that `--list-devices` lists CUDA0.

```bash
cuda=OFF  # Set to ON for the nine profile.
cmake -S . -B build-worker -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=ON \
  -DGGML_RPC=OFF -DGGML_CUDA="$cuda" -DGGML_BACKEND_DL=OFF -DBUILD_SHARED_LIBS=OFF \
  -DLLAMA_BUILD_SERVER=ON -DLLAMA_BUILD_TESTS=OFF -DLLAMA_OPENSSL=OFF
cmake --build build-worker --target llama-server --parallel 2
build-worker/bin/llama-server --version
build-worker/bin/llama-server --list-devices
```

Copy the agreed 9B GGUF from a trusted, complete source. Compare both the model
and runtime against known-good SHA-256 values before starting. Keep runtime
dependencies local to the machine. Use absolute paths below. If the unit, an
override or the installation directory already exists, inventory and back it up
privately first. Do not overwrite a deployment. Do not mount Windows drives.

```bash
set -euo pipefail
umask 077
read -rp 'Absolute path to the transferred worker directory: ' kit
read -rp 'Absolute path to the verified llama-server: ' binary
read -rp 'Absolute path to the verified nine.gguf: ' model
(cd "$kit" && sha256sum SHA256SUMS && sha256sum -c SHA256SUMS)
root="$HOME/.local/share/jarvis-agent"
units="$HOME/.config/systemd/user"
unit=jarvis-agent.service
mkdir -p "$HOME/.local/share" "$units"
for path in "$root" "$units/$unit" "$units/$unit.d"; do
  [[ ! -e "$path" && ! -L "$path" ]]
done
mkdir -m 700 "$root" "$units/$unit.d"
mkdir -m 700 "$root"/{run,runtime,models}
install -m 600 "$kit/worker.py" "$kit/profile" "$root/"
install -m 700 "$binary" "$root/runtime/llama-server"
install -m 600 "$model" "$root/models/nine.gguf"
install -m 600 "$kit/$unit" "$units/$unit"
install -m 600 "$kit/limits.conf" "$units/$unit.d/"
sha256sum "$root/runtime/llama-server" "$root/models/nine.gguf"
systemctl --user daemon-reload
systemctl --user start "$unit"
systemctl --user show "$unit" -p ActiveState -p MemoryCurrent -p CPUQuotaPerSecUSec
```

After the model loads, run the local bridge check. Expect protocol 1, the chosen
profile and model from the table above, and the agreed expiry epoch. Check for
a private Unix socket and no new TCP listener. If sandbox setup fails, inspect
user-unit status and dependencies. Keep protections intact. Leave RPC and
tunneling disabled.

```bash
test -S "$root/run/model.sock"
printf '%s\n' '{"type":"health"}' | /usr/bin/python3 -I "$root/worker.py" request
ss -ltnp
```

## 4. Authorize one key and verify

On the worker, use an existing, owner-only, ordinary `authorized_keys` file. Stop
if it is managed centrally, linked, missing, lacks its final newline or has
unusual ACLs. For a new account arrange ordinary maintenance access separately.
Permit no concurrent edits. Back up the **current** file, build a candidate,
and check it before replacing the file. The check accepts a single exact line
with no other changes. Inspect the forced command and deadline yourself too.

```bash
auth="$HOME/.ssh/authorized_keys"
[[ -f "$auth" && -O "$auth" && ! -L "$auth" && $(stat -c %h "$auth") == 1 ]]
edit=$(mktemp -d "$HOME/.ssh/jarvis-edit.XXXXXXXX")
cp -p "$auth" "$edit/before"
cat "$edit/before" "$kit/authorized_key" > "$edit/after"
python3 -I "$kit/check_key.py" "$edit/before" "$edit/after" "$kit/authorized_key"
cmp "$edit/before" "$auth"
mv -T "$edit/after" "$auth"
```

Test normal access from a second maintenance login. On the laptop, move the key
and install the **paused** registration last. Confirm the key is still restricted
by checking a health request with a harmless, ignored remote command. Only the
health JSON should return. If a shell marker appears, immediately revoke the key
using section 5. Do not enable the worker.

```bash
mv -n "$stage/$peer.key" "$registry/$peer.key"
[[ ! -e "$stage/$peer.key" ]]
cp -n "$stage/kit/$peer.json" "$registry/$peer.json"
cmp "$stage/kit/$peer.json" "$registry/$peer.json"
worker_ssh=(ssh -F /dev/null -T -oBatchMode=yes -oStrictHostKeyChecking=yes
  -oUpdateHostKeys=no -oConnectTimeout=4 -oIdentitiesOnly=yes -oIdentityAgent=none
  -oClearAllForwardings=yes -oForwardAgent=no -i "$registry/$peer.key" "$target")
printf '%s\n' '{"type":"health"}' | "${worker_ssh[@]}" 'echo UNRESTRICTED'
```

After a successful test, open **Settings → Computers**. Select **Refresh list**,
then **Check** on the paused PC. Confirm its label, model and expiry. Choose
**Enable** to verify it again and then **Open Agents**. The list uses local
registrations only. A missing key, superseded registration, expired lease or
failed health check must be fixed before enabling a worker.
Check the model, roles, expiry and **Ready** status. Select **One remote agent**,
choose the PC and send a synthetic prompt. This works without a laptop model.
For `nine`, run `nvidia-smi -l 1` on the worker while it generates a longer
answer. Check the `llama-server` process, VRAM use and GPU activity, then
stop the monitor with Ctrl+C. Bridge health alone cannot verify acceleration.

For a short check open **Time limit**, choose **2 min** and select
**Try an example → Run task**. The default is 15 minutes per job. The
[client](../../AGENT_CLIENT.md) accepts `run --deadline 120` for the same
test, with a range of 10–1800 seconds and a default of 900. On expiry JARVIS
requests cancellation. Check the worker is idle before retrying. Job limits
do not renew a registration or extend the worker's own request limits.

If the native laptop coordinator is available, repeat with **Laptop only**.
Compare accuracy, wall time, token rate and worker memory. Test disconnect,
reconnect and disable with no private tasks. Verify that a cancelled task has
actually stopped before retrying.
Enable startup at user login with `systemctl --user enable jarvis-agent.service`
only for the agreed period. No lingering changes are required. Without an active
user manager, this login-based service may stop after logout.

## 5. Pause, revoke and retire

1. Finish or cancel outstanding work from its submitting client. Choose
   **Pause** in **Settings → Computers** or **Disable** in **Agents**. Check for a remaining job before proceeding. Disabling
   scheduling cannot recall text already sent or terminate a remote process.
2. Keep the ordinary maintenance login open. Check its normal access again.
   Back up the latest authorization file and remove **only** the exact worker
   line from a candidate on the worker. Use the same `auth`, `kit`, `units` and
   `unit` variables as above. Keep editing exclusive. If an older worker lacks
   a staged line, first match the dedicated public key fingerprint against its
   current forced authorization. Preserve the exact matched line privately.
   Stop on uncertainty or multiple matches.

```bash
[[ -f "$auth" && -O "$auth" && ! -L "$auth" && $(stat -c %h "$auth") == 1 ]]
edit=$(mktemp -d "$HOME/.ssh/jarvis-revoke.XXXXXXXX")
cp -p "$auth" "$edit/before"
cp "$edit/before" "$edit/after"
# Delete only the identified authorization from this temporary copy.
nano "$edit/after"
python3 -I "$kit/check_key.py" "$edit/after" "$edit/before" "$kit/authorized_key"
cmp "$edit/before" "$auth"
mv -T "$edit/after" "$auth"
systemctl --user disable --now "$unit"
systemctl --user show "$unit" -p ActiveState -p MainPID
```

3. Confirm inactive, PID zero, no model process for the worker and no socket.
   Repeat the laptop health check above with the exact dedicated key. Require
   **authentication denied** and a successful ordinary login to the same host.
   An offline machine, timeout or JSON error cannot prove revocation. Existing
   SSH sessions may outlive a key edit. Confirm they drained. Leave RPC and the
   laptop tunnel inactive and disabled or absent.
4. On the laptop move only `$registry/$peer.json` and `$registry/$peer.key`
   out of the registry into a fresh private archive under `$stage`. Keep the
   private key mode 0600. On the worker archive only the manifest's unit and
   drop-in after comparing hashes, then run `systemctl --user daemon-reload`.
   Retain weights, private backups, normal login keys, other workers and all
   personal files. Mark the manifest retired. A second run should verify the
   already-absent entries and skip moves. Never restore a whole authorization
   file from backup.
5. Refresh Agents. The retired ID should disappear. Check a laptop-only response
   and any remaining peers. For rollback before expiry, re-add just the exact
   reviewed line to the latest file, restore only the recorded unit and drop-in,
   reload the manager, and repeat paused verification. Restoring a registration
   needs the matching key and current consent. A changed host or expired grant
   needs a fresh enrollment and key.

**Expiry limits** — The registry and bridge reject expired tasks, the model
supervisor checks its deadline about once per second, and OpenSSH checks the
key's expiration at authentication. Clock drift matters. These controls leave
files, keys and unit enablement in place. Existing sessions and already-sent
data still need review. Complete manual retirement even after expiry.

## Offline verification

From the repository root run
`PYTHONPATH=src:tests .venv/bin/python -m unittest test_agent_kit test_agent_status_perf`.
The tests check CPU and CUDA kit generation, paused registration, simulated
runtime flags and health, multiple peers, protocol mismatch, timeout boundaries,
disabled and removed identities, duplicate-key protection and preservation of
unrelated lines. They do not exercise a live SSH daemon, systemd or GPU.
