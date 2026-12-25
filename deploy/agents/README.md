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
| `--profile tiny2` | CPU, four threads, 4 GiB available for the trial | Qwen3.5 2B Heretic Q4_K_M, text and review |
| `--profile tiny4` | CPU, four threads, 6 GiB available for the trial | Qwen3.5 4B Heretic Q4_K_M, text and review |
| `--profile horizon` | CPU, four threads, 9 GiB available | IFM K2 Horizon 3.7B Q4_K_M, reasoning, coding, text and review |
| `--profile horizon-heretic` | Same CPU and memory, verified IFM template | K2 Horizon 3.7B Heretic Q4_K_M, same roles |
| `--profile horizon7-heretic` | CPU, four threads, 13 GiB available, verified IFM template | K2 Horizon 7B Heretic Q4_K_M, reasoning, coding, text and review |
| `--profile gemma12-heretic` | CPU, four threads, 13 GiB available | Gemma 4 12B Heretic Q4_K_M, reasoning, coding, text and review |
| `--profile qwen4-35-iq4-cpu` | CPU, four threads, 28 GiB available and 33 GiB free SSD | Qwen 4 35B A3B SC117 UD-IQ4_XS with both shards |
| `--profile qwen4-35-iq3` | NVIDIA 6 GB, six CPU threads, 21 GiB available and 30 GiB free SSD | Qwen 4 35B A3B GSQ-RCO IQ3_S with both shards |
| `--profile cascade30-heretic` (experimental) | CPU, four threads, 29 GiB available | Nemotron Cascade 3 30B A3B Heretic Q4_0_L, reasoning, coding, text and review |

The updated worker bridge can request an exact input count from the local
llama.cpp server in one request. When that endpoint is unavailable it falls
back to applying the chat template and tokenizing the result. A malformed
count stops the request. Updating the laptop alone leaves existing PC
installations unchanged. The usual kit installation includes this change.

The 9B profiles use `models/nine.gguf` and six inference threads. The small
CPU profiles use four threads and their own `models/tiny2.gguf` or
`models/tiny4.gguf`. They run with thinking off. The small-profile kit
sets a 390% CPU quota, a 4 GiB memory high watermark and a 5 GiB hard
limit. Its llama-server must support `--sleep-idle-seconds`. After 60
idle seconds it releases the weights. The next request wakes the model.
Keep a separate account and dedicated key for document checks.
Neither small profile supports the dedicated Compute role switch.

Both 3.7B Horizon profiles use four threads with a 390% CPU quota. The service
sets a 7 GiB high watermark and an 8 GiB hard limit, disables service swap
and releases idle weights after 300 seconds. The worker always counts the
formatted prompt locally. With room for at least 320 generated tokens it
requests up to 256 reasoning tokens. Shorter requests use direct answers.
Give a four-core worker time to finish. Try a 120-second deadline for a
single task, or 180 seconds when the laptop also needs to review its work.
The worker has the same restricted text interface as the other profiles.

Every profile defaults to one 8,192-token slot. Some profiles can use a
[larger context](#optional-larger-context) with the same 8,192-token reply
ceiling. If a request might
overflow, the local model counts the formatted prompt and reserves 32 more
tokens before setting the reply limit. The laptop also budgets for elapsed
time and measured speed. A bridge without this capability remains limited
to 1,536 reply tokens. The 9B kit limits CPU time to three cores, sets memory
high at 11 GiB and hard-limits host memory to 14 GiB with service swap disabled.
These limits do not cap VRAM. The `nine` profile requests full offload to CUDA0
with automatic fitting off. Check available VRAM for both weights and context.
Use `cpu` when unsure. The registration and worker must use the same profile.

## 1. Confirm the machine and check resources

On the target Linux PC, run `python3 -I deploy/agents/preflight.py` from the
checkout, or copy this standalone script and run it directly. The default
checks 9B CPU inference. Use `--profile tiny2` or `--profile tiny4` for the
corresponding smaller Qwen model, `--profile horizon` or `--profile horizon-heretic`
for K2 Horizon, `--profile nine` for the 9B CUDA worker or
`--profile documents` for the separate [document checker](../utilities/README.md).
The latter checks Python, free memory and disk headroom without requiring
a GPU or model-sized allocation. On Linux systems with udev memory data,
compare `configured_mt_s` with `reported_mt_s`. Missing entries indicate
unavailable telemetry. The report excludes module serial numbers.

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
  Exit 1 means review the warnings. RAM and storage margins are initial estimates for each profile. Check any tighter cgroup limits, disk quota and separate build space.
  A listed display driver says nothing about measured inference acceleration.

### Recheck an existing worker after a RAM change

Run `python3 -I preflight.py --profile nine` for the 9B GPU profile or choose
the profile actually installed. The `active_worker_limits` list reads visible
cgroup v2 counters for user and system `jarvis-agent.service` units and
the dedicated system `jarvis-optiplex.service`. Values include charged file cache. A peak covers the current
cgroup lifetime. A missing counter appears as null. An empty list means the
standard locations were unavailable. Parent limits may be tighter.

A hard cap at or above usable RAM, an unlimited cap, an unreadable cap or
a recorded out-of-memory kill triggers review. Keep room for the operating
system and compare with an actual peak under load. The check never changes
a running service. If the machine switches between AI and Compute, its role
grant may pin the service file. Plan the service and grant together.
Use `--profile documents` to evaluate just the model-free document checker.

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
profile=cpu  # Use the profile name from the table above.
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

For an optional read-only check in **Security Center**, add `--protection` to
the `prepare.py` command above. This includes `worker/defense_posture.py` in
the checksums and installation manifest. The default kit omits the helper.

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

Copy one matching text GGUF from a trusted, complete source. The small
profiles were tested with [2B](https://huggingface.co/darrellbest/Qwen3.5-2B-Heretic-GGUF)
and [4B](https://huggingface.co/darrellbest/Qwen3.5-4B-Heretic-GGUF) Q4_K_M
weights. The vision projector is unnecessary for text tasks. Compare both the model
and runtime against known-good SHA-256 values before starting. Keep runtime
dependencies local to the machine. Use absolute paths below. If the unit, an
override or the installation directory already exists, inventory and back it up
privately first. Do not overwrite a deployment. Do not mount Windows drives.

### K2 Horizon weights and formatting

For `horizon`, use [IFM’s Q4_K_M reference file](https://huggingface.co/IFM/K2-Horizon-3.7B-GGUF/tree/74c97de35ddd0fbbd6f32dbfd8b39b18cf69e04b)
named `K2-Horizon-4B-Q4_K_M.gguf`. The publisher rounds the name to 4B.

For `horizon-heretic`, use [the community Q4_K_M file](https://huggingface.co/mradermacher/K2-Horizon-3.7B-heretic-GGUF/tree/aa4f5af4271d225443df135a018e979065392a2d)
named `K2-Horizon-3.7B-heretic.Q4_K_M.gguf`. Its embedded template can mix
reasoning and final text. Use the IFM template with these weights. Run this
once on the staging computer with Python 3.11 or later, from the project
root, and transfer only the generated template and community weights to
the worker. The extractor checks both reference and template hashes and
refuses to replace an existing file.

```bash
python3 -I deploy/agents/horizon_template.py /path/to/K2-Horizon-4B-Q4_K_M.gguf /path/to/horizon.jinja
```

### Optional worker checkpoints

Use the same profile for preflight, kit preparation and registration. These
profiles are for AI workers only. An existing dedicated Compute role grant
is bound to its original profile. Keep that profile to preserve role switching.

- `horizon7-heretic` uses [`K2-Horizon-7B-heretic.Q4_K_M.gguf`](https://huggingface.co/mradermacher/K2-Horizon-7B-heretic-GGUF/tree/9428513bdd0356f63d6a9ce56115587ac6a63c84). Use the verified `horizon.jinja` extracted above. The service has a 10 GiB high watermark and an 11 GiB cap. It counts formatted prompts, requests reasoning at 320 tokens, disables service swap and releases idle weights after 300 seconds.
- `gemma12-heretic` uses [`gemma-4-12B-it-heretic-Q4_K_M.gguf`](https://huggingface.co/igorls/gemma-4-12B-it-heretic-GGUF/tree/f307c17c8c1a5095bfdb6cb94f18cb6f2c9f122c). Use the embedded template with a runtime supporting `--no-repack`. The service has a 10 GiB high watermark and an 11,520 MiB cap. It counts formatted prompts, requests reasoning at 320 tokens, disables service swap and releases idle weights after 300 seconds.
- `qwen4-35-iq4-cpu` uses [SC117 UD-IQ4_XS](https://huggingface.co/SC117/Qwen4-35B-A3B-abliterated-UD-GGUF/tree/4506910f25535c114bb2139213518677e6c1335e/UD-IQ4_XS-abliterated). Both files are required. Use a CPU build with Qwen 4, `--no-repack` and lazy mmap. It runs on four threads, caps the service at 26 GiB, disables service swap and releases the weights after five idle minutes. Allow filesystem cache headroom on the host.
- `qwen4-35-iq3` uses [SC117 GSQ-RCO IQ3_S](https://huggingface.co/SC117/Qwen4-35B-A3B-abliterated-GSQ-RCO-GGUF/tree/6e9fe5b00021fe8b28d062e8467598b855819dc0). Select shard 1 and the matching 11.52 GB IQ4_NL lookup table. Use a CUDA build with Qwen 4, lazy mmap, Flash Attention and Q8_0 KV support. The profile keeps the first 32 layers’ experts on the CPU, uses six threads and sets 18/20 GiB memory thresholds with service swap off. The kit expects the two exact checksums below. Use the first file at the model prompt.
- **Experimental** `cascade30-heretic` uses [`Nemotron-Labs-Cascade-3-30B-A3B-Heretic-Q4_0_L.gguf`](https://huggingface.co/synthetic0x/Nemotron-Labs-Cascade-3-30B-A3B-Heretic-GGUF/blob/7f8e0574184b722c7dd04986222f0268d2d85e4b/Nemotron-Labs-Cascade-3-30B-A3B-Heretic-Q4_0_L.gguf). Run `python3 -I deploy/agents/preflight.py --profile cascade30-heretic` and stage with the same flag. Check for 29 GiB each of available RAM and disk space. This uses Gemma’s runtime settings with a 390% CPU quota, 24 GiB high watermark, 26 GiB cap and service swap disabled. Test actual answer quality, peak memory and speed before replacing a working model.

### Install the selected profile

```bash
set -euo pipefail
umask 077
read -rp 'Absolute path to the transferred worker directory: ' kit
read -rp 'Absolute path to the verified llama-server: ' binary
read -rp 'Absolute path to the verified GGUF for the selected profile: ' model
(cd "$kit" && sha256sum SHA256SUMS && sha256sum -c SHA256SUMS)
read -r profile expiry < "$kit/profile"
case "$profile" in
  cpu|nine) weights=nine ;;
  qwen4-35-iq3|qwen4-35-iq4-cpu) weights="$profile-00001-of-00002" ;;
  tiny2|tiny4|horizon|horizon-heretic|horizon7-heretic|gemma12-heretic|cascade30-heretic) weights="$profile" ;;
  *) echo 'Unknown worker profile' >&2; exit 1 ;;
esac
if [[ "$profile" == horizon-heretic || "$profile" == horizon7-heretic ]]; then
  read -rp 'Absolute path to the verified horizon.jinja file: ' template
  [[ -f "$template" && ! -L "$template" ]]
  [[ $(sha256sum < "$template" | cut -d' ' -f1) == f6e3cd6dbf0f95016fff531f41f921dee541025733c14580a881cf5a5f9fa750 ]]
fi
if [[ "$profile" == horizon-heretic ]]; then
  [[ $(sha256sum < "$model" | cut -d' ' -f1) == fb145356a55f93ac721e4d32c28b2ea42c5c8193e747a9d5fc3c0fcfcca12fd2 ]]
elif [[ "$profile" == horizon ]]; then
  [[ $(sha256sum < "$model" | cut -d' ' -f1) == 07773aed93890d4f5d08b421430000d5c8d73cefc74fbdc32e67d820f23207b2 ]]
elif [[ "$profile" == horizon7-heretic ]]; then
  [[ $(sha256sum < "$model" | cut -d' ' -f1) == 0f6a49452a9ec380772232dc4a727de3c1ab24b816a340e6208ac657d5271cd8 ]]
elif [[ "$profile" == gemma12-heretic ]]; then
  [[ $(sha256sum < "$model" | cut -d' ' -f1) == 4fd210357e88971a5d836f07974193f56c0d79114ca08b93ea986ca2c23cab5f ]]
elif [[ "$profile" == qwen4-35-iq3 || "$profile" == qwen4-35-iq4-cpu ]]; then
  read -rp 'Absolute path to the second GGUF (IQ4_NL): ' lookup
  [[ -f "$lookup" && ! -L "$lookup" ]]
  if [[ "$profile" == qwen4-35-iq3 ]]; then
    expected=a1f258fcbb23f8e8aa598e2d42a90fb83268501a7403e4d9c245b5c8d96f8cda
  else
    expected=7cfc30e5159a67346061c2084cf4e65f068b2b0ad17c12f255903767acdf317f
  fi
  [[ $(sha256sum < "$model" | cut -d' ' -f1) == "$expected" ]]
  [[ $(sha256sum < "$lookup" | cut -d' ' -f1) == 419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4 ]]
elif [[ "$profile" == cascade30-heretic ]]; then
  [[ $(sha256sum < "$model" | cut -d' ' -f1) == 14060553d90ad9be8ead83ae99ff9aef6be07725e715cced2d5aba6f9f72ea92 ]]
fi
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
install -m 600 "$model" "$root/models/$weights.gguf"
if [[ "$profile" == qwen4-35-iq3 || "$profile" == qwen4-35-iq4-cpu ]]; then
  install -m 600 "$lookup" "$root/models/$profile-00002-of-00002.gguf"
fi
if [[ "$profile" == horizon-heretic || "$profile" == horizon7-heretic ]]; then
  install -m 600 "$template" "$root/models/horizon.jinja"
fi
install -m 600 "$kit/$unit" "$units/$unit"
install -m 600 "$kit/limits.conf" "$units/$unit.d/"
sha256sum "$root/runtime/llama-server" "$root/models/$weights.gguf"
systemctl --user daemon-reload
systemctl --user start "$unit"
systemctl --user show "$unit" -p ActiveState -p MemoryCurrent -p CPUQuotaPerSecUSec
```

### Optional larger context

For `nine`, `qwen4-35-iq3`, `qwen4-35-iq4-cpu`, `gemma12-heretic` and `cascade30-heretic`, first verify the
default slot. Pause the worker and wait for outstanding jobs to finish.
On the worker, as the service user, choose `16384` or `32768`. Start with
16K and check memory before moving to 32K. The `nine` profile keeps its
original cache precision at 16K. At 32K it requires Flash Attention and Q8_0
key and value caches. Run the same tasks at both settings before choosing.

```bash
root="$HOME/.local/share/jarvis-agent"
size=16384
(umask 077; python3 -I -c 'import sys; open(sys.argv[1], "x").write(sys.argv[2] + "\n")' "$root/context_tokens" "$size") &&
  systemctl --user restart jarvis-agent.service
```

Keep the directory mode 0700. The worker accepts a single regular file
owned by its user, mode 0600 or 0400, with the exact number and one newline.
The command refuses to overwrite an existing setting. To change or undo it,
move the file to a fresh private backup first. Restart without the file for
8K. Verify that the health response below reports the chosen `context_tokens`
before resuming. At 8K this field is absent. Older hubs still use 8K and
the peer prompt limit remains 20,000 characters.

### Optional Security Center check

Only if the PC owner agrees, install the verified helper from the kit with
`install -m 600 "$kit/defense_posture.py" "$root/"`. Keep the directory private
(mode 700). On an existing PC, use the verified maintenance connection, back
up the existing files, then update only `deploy/agents/worker.py` and
`src/jarvis/defense_posture.py` as `worker.py` and `defense_posture.py` in
`~/.local/share/jarvis-agent/` (both mode 600, owned by the worker user,
no links). Record both hashes. The bridge starts per request. This update
needs no new key, port, privilege, model load or service restart.

Select the enabled PC in **Security Center** to request one reading over
the existing SSH channel. It reports AppArmor and UFW flags, a reboot hint,
the age of the APT refresh marker, a failed system unit count and root disk
usage. Missing values mean unknown. There is no general command facility.
Paused, expired and dedicated Compute registrations cannot be checked.
Move the helper out of the installation directory to revoke the check.
Older bridges can still serve chat but cannot provide these readings.

### Verify the model bridge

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
test, with a range of 10–14,400 seconds and a default of 900. On expiry JARVIS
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
`PYTHONPATH=src:tests .venv/bin/python -m unittest test_agent_kit test_worker_context test_agent_status_perf`.
The tests check CPU and CUDA kit generation, paused registration, simulated
runtime flags and health, multiple peers, protocol mismatch, timeout boundaries,
disabled and removed identities, duplicate-key protection and preservation of
unrelated lines. They do not exercise a live SSH daemon, systemd or GPU.
