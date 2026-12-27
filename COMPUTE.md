# Compute hub

Open **Compute** in the JARVIS sidebar. The laptop is the hub. It shows its own
hardware readings and coordinates work on separately enrolled Linux PCs.
[Spare laptop compute](#spare-laptop-compute) can also use the hub itself.
The hub can use up to eight PCs at once with **one job per PC**. The offline tests need no wallet, model or subscription. **Compute** and **Agents** use separate
permissions. A PC can be registered for either workspace or both. Use
[dedicated mode](#dedicate-a-desktop-to-randomx) to reserve a desktop for
Compute and keep JARVIS from assigning it AI work.

## Live hardware

Choose **Home → My PCs → Live hardware** or search for **SSD read** with
**Ctrl+K**. During a reply, **PCs → Live hardware** opens a read-only view
beside chat. Checking hardware leaves your models and jobs alone.

Each enrolled PC reports its own CPU, threads, load, temperature, usable RAM
and graphics. A dash means a measurement was unavailable. Intel graphics can
show **Asleep** or **Deep idle**. Deep idle is the fraction of a short sample
spent in the [Intel driver's RC6 state](https://github.com/torvalds/linux/blob/master/drivers/gpu/drm/i915/gt/intel_gt_sysfs_pm.c).
An awake GPU can still be idle. Integrated graphics share RAM, so their memory
doesn't add to available NVIDIA VRAM.

Drive speeds come from [Linux block counters](https://docs.kernel.org/block/stat.html).
The first sample is a short snapshot. Later samples average activity between
updates, including brief bursts. Totals start at boot or device attachment.
These are actual reads and writes seen by Linux, not a maximum-speed test.
Drive labels omit file paths and serial numbers. Partitions and stacked
volumes are excluded to keep the same bytes from being counted twice.

A paired AI worker can report hardware while its Compute jobs remain disabled.
Older workers can still report CPU and RAM even if they lack drive sensors.

### Keep monitoring an always-on PC

By default, hardware readings end when the PC's job permission expires.
An optional one-year, read-only key keeps the CPU, RAM, graphics and drive
readings available after that. **Monitoring only** means jobs are disabled.
Use **Pause monitoring** or **Resume monitoring** on the PC card. A pause
or loss of access clears the readings. Granting more job time is separate.

On a PC already paired through Quick Compute, run the following from the
hub checkout before the job permission expires. Substitute the registered PC
ID and the hub's fixed LAN IPv4 address. Installation and removal require the
PC's pinned operator SSH login. Add `--socket /path/to/private-socket` for an
existing operator connection. Checking uses only the restricted key.

```sh
python3 scripts/monitor_setup.py install PC_ID --from-ip HUB_IPV4
python3 scripts/monitor_setup.py check PC_ID
```

To remove this permission, run `python3 scripts/monitor_setup.py revoke PC_ID`.
If removal is interrupted, reconnect and repeat it. Keep the local pairing
files until removal succeeds. Revoke before renewing or replacing the PC
pairing. A changed source IP also requires revoking and installing again.
The monitor key can invoke only the hardware helper. It cannot start jobs,
switch roles, transfer documents or open an interactive session.

## Document checks

Open **Compute → Document checks**. A laptop check runs a short, bounded
Python process. It works offline with **Stop Compute** active and all
language models unloaded. The optional [document checker PC](deploy/utilities/README.md)
requires separate enrollment. A regular Compute or AI registration never
grants document access.

1. Put a disposable UTF-8 file such as `trial.txt` in the configured
   workspace, normally `~/JarvisWorkspace`. Try two identical lines and
   one different line. Use the relative name `trial.txt` in the form.
2. Keep **Laptop** selected. **Preview check** reads the file locally
   and shows its size and fingerprint. The preview expires in two minutes.
   Choose **Run locally** and look for one repeated line.
3. For a remote check, select a trusted registered PC, preview the file
   again and check the destination before sending. The selected PC
   receives the entire file contents. Cancel stops work where possible.
   Already sent bytes cannot be recalled. There is no automatic retry.
4. Read the counts and estimated zlib size. The original stays in place.
   Repeated lines count extra copies of exact nonblank lines. JSONL
   examples are rows containing a prompt and response or a user message
   followed by an assistant answer. Malformed rows are counted separately.
   Nothing enters memory or training, and no example is approved by this check.

Only TXT, Markdown, CSV or JSONL files up to 16 MiB, 100,000 lines and
256 KiB per line are accepted. Links, hidden paths, binary files, images
and archives are excluded. One job runs at a time. The last report stays
in the app process until another run or restart. **Activity → Tool audit**
keeps job IDs, worker IDs, sizes, types and status without the document
name, text, fingerprint or credentials. A remote report checks the returned
format and fingerprint. Only use PCs you trust to compute accurate counts.

**Stop Compute** and the Security remote pause both block new remote checks
and interrupt active transfers. Changing the registration or file requires
another preview. Allowing Compute enables remote work without sending a
document. It does not automatically start a benchmark or mining session.

## Run an offline test

1. Under **Offline benchmark**, choose a worker PC and a job. A worker can
   offer only the workloads authorized when it joined. Start with two CPU
   threads on a shared PC. For a dedicated PC, compare the recommended
   RandomX setting with lower thread counts. The GPU test chooses its own
   configuration.
2. Click **Queue test**. For ten seconds the hub samples CPU load, temperature
   and available memory. It cancels if the PC is busy, is too hot, lacks a
   required reading or has insufficient room. Check the device cards and retry
   manually when ready.
3. Follow the status on this screen. Closing the browser tab leaves an
   already queued test under the local service's control. **Stop test**
   cancels one worker’s entire test series. **Pause** suspends one PC's Compute registration and
   requests cancellation of its current job. **Resume** permits new requests.
4. **Stop Compute** requests cancellation on all workers and blocks jobs across service
   restarts. **Allow Compute again** clears that block. Neither button changes
   AI tasks. A stop request and confirmation of worker exit are separate.
   On loss of contact, check the PC before treating the device as idle.
5. **Recent tests** shows the five newest successful results from the last
   ten stored on the hub. These are synthetic tests. They read no personal
   files and earn no rewards.

| Workload | Timed sample | Hard limit | What the result measures |
| --- | ---: | ---: | --- |
| Compression | 15 s | 30 s | MiB/s on a repeated 1 MiB synthetic buffer at zlib level 6. This is much more compressible than most real data. |
| GPU memory copy | 8 s | 25 s | Payload MiB/s between two 32 MiB buffers on one NVIDIA OpenCL device. Includes monitoring and synchronization. The worker checks a sample of the copied bytes. |
| RandomX | 74 s | 90 s | Mean of reported 10-second CPU hash-rate samples during a bounded portion of the XMRig offline benchmark. Neither a full benchmark nor a pool result. |

## Schedule tests on one or more PCs

Choose **Schedule or repeat a test** to delay a start by up to 24 hours.
Pick a window of 1–60 minutes, one to three runs, and 30–900 seconds of
cooldown between runs. Allow enough time for preflight, the hard runtime
limit and five seconds of margin per run. For example, two RandomX samples
with a 90-second cooldown fit inside a six-minute window.

To start another PC while the first is busy, select a free PC and submit
its own job. Each PC has its own stop control. **Compute activity** displays
the latest 12 transitions out of 48 retained privately on the hub. An
unreachable worker does not cancel a different worker’s series.

Closing the tab has no effect on schedules. Pause, cancellation, a changed
registration, loss of contact or a failed safety check ends the affected
series. No missed run is replayed. Restarting JARVIS discards schedules.
Rendered results can outlive the registration that produced them.

## Estimate hourly earnings

Use the hourly estimate shortcut at the top of Compute or scroll to
**Monero earnings estimate**. The calculator uses the newest successful
RandomX measurement for each PC and thread count. The hub retains up to
24 such measurements separately from recent test history. With one PC, the
fastest available thread setting is preselected. With multiple PCs, check
the machines to include. Each contributes at most one speed. CPU compression
and GPU memory bandwidth never count toward hashrate.

- **Refresh rates** makes two HTTPS requests from the hub, to
  [CoinGecko](https://www.coingecko.com/en/coins/monero/cad) for CAD prices of XMR, POL and SOL
  and [P2Pool](https://p2pool.io/api/network/stats) for Monero network
  difficulty. These requests send no device identity, benchmark data or
  credentials. As with ordinary web access, providers can see the requesting
  IP address. Results are cached locally, and refreshes are limited to one
  per minute. The timestamp reflects the older input. Rates older than one
  hour are marked stale. Check for example, saved or edited rates.
- **Edit rates, hours and costs** lets you change the network rate, price,
  pool fees, rejected work and power costs. Zero electricity cost is the
  initial assumption. For paid electricity enter combined incremental
  watts at the wall. The net estimate excludes hardware wear, withdrawal
  fees, exchange costs and taxes. Monthly totals use the hours per day
  you entered. A payout threshold is an example only.
- **Compare a pool statement** divides a reported XMR credit by elapsed
  hours, including downtime. Enter an amount already net of pool fees.
  JARVIS converts it at the selected price. These entries and calculator
  edits stay in this tab. This is a manual check, not a wallet balance.

The [Monero protocol](https://docs.getmonero.org/technical-specs/) targets
one block every 120 seconds. The illustration uses 0.6 XMR per block and
ignores transaction fees, pool variance and downtime while marked active.

```text
Gross CAD per active hour = combined H/s × 18 × CAD per XMR ÷ network H/s
After pool losses = gross × (1 − pool fee fraction) × (1 − rejected fraction)
Estimated net per active hour = after pool losses − watts ÷ 1,000 × CAD per kWh
```

Offline tests earn zero. Ordinary device refreshes and offline tests
make no public requests. **Refresh rates** fetches public prices and difficulty.
A confirmed mining session makes separate network requests as described below.

## Spare laptop compute

Use this optional card to try the laptop while the desktop is working.
Each device needs its own approval. No language model is required. The hub
never evicts a loaded model to make room and never restarts a stopped job.

### Use the laptop

If the card says laptop testing is not installed, see [install or remove
the optional profile](#install-or-remove-the-optional-profile). To validate
mixed-case Polygon addresses, use `python3 install.py --compute-payout` on
a fresh install. If you already installed JARVIS, you can add the check
with `.venv/bin/python -m pip install 'pycryptodomex==3.23.0'`. Neither
command installs a miner or starts any work.

1. Plug in the laptop and finish any active chat, agent, import or training
   job. If the laptop runs hot, try **Power Saver** in Ubuntu first. JARVIS
   leaves the system power profile alone.
2. Open **Compute → Spare laptop compute → Test this laptop or set up a
   POL session**. Choose **RTX 4050 · 20% compute** for Quantus, or one or
   two efficiency cores for RandomX. Choose one workload at a time.
3. Select **Run offline test**. It has no network access, runs for at most
   115 seconds and earns nothing. A successful measurement qualifies that
   hardware choice for 24 hours. Choose **Estimate POL earnings** to use
   public unMineable rates. JARVIS sends two generic example speeds. Your
   measurement and address stay local. Use **Refresh rates** for a CAD quote.
4. For a live trial, use only a public **POL on Polygon PoS** receiving
   address. Choose **Review 15-minute session**. Check the full address,
   network, [minimum](https://unmineable.com/coins/POL), fees,
   [eligibility and terms](https://unmineable.com/support/article/term-and-conditions-platform-usage).
   The pool certificate is self-signed. The pin matches the certificate
   observed at setup. A certificate authority has not verified its identity.
   Confirm the fingerprint independently with the pool before trusting it.
5. **Start laptop mining** consumes the approval, which expires after two
   minutes. The provider learns your public address and IP. JARVIS keeps
   the address in memory for this operation and saves measurements without
   it. XMRig uses a separate developer connection. WildRig NG checks its
   publisher's fee over HTTPS and stops if the fee is unknown or nonzero.
   Accepted shares alone do not prove that a payment arrived.
6. **Stop laptop work** leaves the desktop running. **Stop Compute** stops
   both and blocks new jobs. Closing the tab does not stop work. Every live
   laptop session ends within 15 minutes and requires fresh review to repeat.

### Resource limits

The CPU must be below 65 °C at startup. The GPU option requires one RTX
4050 Laptop GPU below 48 °C, under 20% utilization and at least 4.5 GiB
of free VRAM. During GPU work 3 GiB must remain available. WildRig's 20%
request controls the workload. NVIDIA can still show 100% busy time and
power is not capped at 20%. CPU mining is pinned to Intel efficiency
cores. Both CPU choices share a total quota of one core at low priority.

Work stops at 75 °C CPU temperature or, for GPU work, 75 °C GPU
temperature. Losing AC power, dropping below 10 GiB available RAM, losing
required sensor readings or starting a JARVIS job also stops laptop work.
Jobs run as temporary user services. An independent time limit remains
in force if the hub disappears. Check the status before starting again.

### Install or remove the optional profile

From the source checkout with `deploy/compute`, use a Linux user systemd
session with sandboxing, AC and temperature sensors. CPU work requires
Intel hybrid core masks and frequency information. For GPU work install a
working NVIDIA driver. Review the third-party programs before enabling
them. Supply the extracted static Linux x64 executable from
[XMRig 6.27.0](https://github.com/xmrig/xmrig/releases/tag/v6.27.0) and,
for the GPU option, the original Linux archive from
[WildRig NG 1.0.14](https://github.com/andru-kun/wildrig-ng/releases/tag/1.0.14).
The setup script checks the pinned hashes and installs private copies.
It does not download or start a miner.

```bash
.venv/bin/python scripts/compute_spare_setup.py enable --xmrig /path/to/xmrig --wildrig /path/to/wildrig-ng-linux-1.0.14.tar.gz
```

For CPU only, omit `--wildrig` on a fresh installation. Stop laptop work
before removing the profile.

```bash
.venv/bin/python scripts/compute_spare_setup.py disable
```

## GPU readiness

**Compute → GPU readiness** reports each enrolled worker separately. Expand
**Check GPU requirements** for the free-memory budget, CUDA capability,
load and temperature. Opening the screen does not start GPU work.

A GPU can be idle while a language model occupies most of its memory.
On an opted-in AI worker, the separate user service starts llama-server
with its model loaded to reduce response time. Compute does not stop or
reconfigure that service. Linux can keep an enabled user service running
after logout when lingering is enabled.

The host prefers NVIDIA's free-memory reading. Older workers that only
report total and used memory show an upper bound, since the driver can
reserve additional memory. To update an idle worker's read-only sensors,
use the original operator SSH login from the JARVIS project folder.

```sh
.venv/bin/python scripts/compute_metrics_setup.py workshop
```

The updater verifies the existing enrollment and previous source, keeps
versioned recovery copies, replaces each file atomically and tests the
restricted key. Quick PC backups may be beside the worker directory to keep
older removal kits working. For an existing paired AI role the updater also
checks the role reservation and upgrades the read-only request handler.
It leaves permissions, expiry dates and running models unchanged.

### Two different memory budgets

| GPU workload | Planning floor | Purpose |
| --- | ---: | --- |
| Quantus | 640 MiB free | A short offline CUDA sample for one 6 GiB Pascal card with compute capability 6.1. |
| Etchash | 5,120 MiB free | Initial capacity check. The [ETC dataset](https://pool.kryptex.com/etc/dag-size-calculator) alone occupied about 4,480 MiB at epoch 432. Recheck its size before choosing a miner. |

These thresholds are local planning estimates. A candidate still needs a
supported runtime and representative measurement. A **GPU memory copy**
test measures bandwidth and cannot predict income. Quantus, Etchash and
RandomX use different units of work. Never add their hash rates or apply
the CPU earnings calculator to a GPU result.

### Compare two Quantus clients offline

Use an idle x86-64 Linux desktop already enrolled for Compute with
`--gpu-copy`, the original operator SSH login, an NVIDIA driver, and a
single 6 GiB Pascal card with compute capability 6.1. Both tests require
Linux Landlock ABI 6 or newer, user systemd and working GPU telemetry.
Only start a test when other workloads have finished.

**WildRig NG** uses the [unmodified Linux 1.0.14 archive](https://github.com/andru-kun/wildrig-ng/releases/tag/1.0.14).
Check the publisher and license before using this third-party executable.
The command checks the archive and executable hashes, copies only the
executable and test wrapper into a temporary directory on the worker,
and deletes them after the run. The startup scripts in the archive never run.

```sh
.venv/bin/python scripts/compute_gpu_sample.py workshop \
  --wildrig /path/to/wildrig-ng-linux-1.0.14.tar.gz
```

This test requests 50% of the GPU compute units for a ten-second benchmark.
That setting does not limit power or guarantee utilization. The card must
start below 48 °C. At 75 °C the monitor aborts the run and discards the result.
JARVIS averages the reported 10-second MH/s totals during the short sample.
The GPU and total rows report the same work and are counted once.

**Quantus 4.2.1** provides a baseline.

The operator provides the [Quantus v4.2.1 Linux x86-64 executable](https://github.com/Quantus-Network/quantus-miner/releases/tag/v4.2.1)
and the [NVIDIA CUDA 12.9.86 NVRTC archive](https://developer.download.nvidia.com/compute/cuda/redist/cuda_nvrtc/linux-x86_64/cuda_nvrtc-linux-x86_64-12.9.86-archive.tar.xz).
This uses [CUDA 12.9 for Pascal](https://developer.nvidia.com/blog/navigating-gpu-architecture-support-a-guide-for-nvidia-cuda-developers/).
Use the original release files. The command checks their SHA-256 digests
and extracts only the two required regular library files.

```sh
.venv/bin/python scripts/compute_gpu_sample.py workshop \
  --binary /path/to/quantus-miner-linux-x86_64 \
  --nvrtc /path/to/cuda_nvrtc-linux-x86_64-12.9.86-archive.tar.xz
```

The baseline transfers about 117 MiB over SSH to private scratch space.
It requires a card below 65 °C and stops at 78 °C. It reports the
client’s total hashes divided by its timed interval.

Both tests run with one GPU, zero CPU mining workers and a 32-second
hard limit including startup. The supervisor checks for blocked network
socket families, while Landlock limits the executable’s access to driver
files, libraries, scratch space and the read-only staged files. The test
fails closed if these controls cannot be installed. Neither client
receives a wallet address. The tests stop below 256 MiB of free GPU memory
or on a sensor failure. Losing the
operator connection or revoking the worker stops the test. The separate
CPU pool and offline tests share the same worker lock. Keep AI tasks idle
during the sample. No driver, system package or permanent miner is installed.

A successful sample appears in **GPU readiness** with the date, speed,
and peak temperature. The hub retains a separate local result per client
and registration. When both are present, the percentage compares those
two short offline readings only. Startup, thermal throttling, pool fees,
share acceptance and actual payouts require separate checks. The [official Quantus client](https://github.com/Quantus-Network/quantus-miner)
uses a node protocol which is different from the provider's GPU pool
protocol. Paid GPU work requires a verified pool client, a separate
permission, and an explicit session review. No GPU pool login or wallet
details are used by this test.

### Choosing a GPU client for Brave Wallet

Brave receives the payout asset on its chosen network. The pool handles
conversion from the work done by the GPU. The [unMineable POL page](https://unmineable.com/coins/POL)
lists Quantus and a minimum of 3 POL on Polygon PoS at the time of testing.
Use the [pool calculator](https://unmineable.com/calculator?coin=POL)
with an algorithm-specific rate. Results reflect past conditions. Review
the [pool terms](https://unmineable.com/support/article/term-and-conditions-platform-usage)
and active miner fees separately. The [WildRig guide](https://github.com/andru-kun/wildrig-ng)
documents TLS certificate verification as opt-in and allows fee updates.
The two advertised Quantus TLS endpoints presented self-signed certificates
during testing. The existing RandomX certificate pin did not match them.
The optional GPU trial uses a separate first-use pin. Its identity has
not been confirmed independently by the pool. If you do not trust the
observed certificate, leave the GPU unchecked. Check login, job delivery
and accepted shares separately from the offline benchmark.

## Pool mining

The default is off. One approved session can run at a time on a separately
permitted remote PC. A separately reviewed [laptop session](#spare-laptop-compute)
can run alongside it. Approval covers one session on one device.
The pool converts the value of CPU RandomX work to the selected asset. For
a short POL session you can optionally add Quantus work on the same PC’s
GPU. No model or agent is required.

### Start with one short session

1. Open **Compute → Pool mining → Set up one mining session**.
   Select **POL on Polygon PoS** or **SOL on Solana**. Choose a worker,
   CPU threads and a time limit. Try 15 minutes first using the fastest
   stable setting from your offline RandomX tests. Shared PCs offer 2, 4
   or 6 threads, subject to capacity. [Dedicated desktops](#dedicate-a-desktop-to-randomx)
   can also offer 8, 10 or 12. CPU sessions can last one or six hours.
   For an eligible GPU, select POL and 15 minutes, choose the PC first,
   then check **Add GTX 1060** after setting CPU threads.
2. In [Brave Wallet](https://support.brave.app/hc/en-us/articles/10685629377549-How-do-I-deposit-tokens-or-assets-into-Brave-Wallet),
   go to **More → Deposit**, select the same asset on the same network,
   then **Continue → Copy**. Paste **only the public receiving address**
   in JARVIS. No sign-in, connection, password, recovery phrase, wallet
   permissions, private key or signature is needed. Linking Brave Rewards
   does not fill this field.
3. Click **Review**. This checks the destination format locally. It cannot
   prove ownership or tell networks apart that share an address format.
   Compare every character with Brave. If you used this address with
   unMineable before, [verify its payout network](https://unmineable.com/support/article/what-is-multi-chain-support-and-how-to-use-it)
   in the pool dashboard. JARVIS checks the public default only.
4. Review the [provider terms and eligibility](https://unmineable.com/support/article/term-and-conditions-platform-usage)
   yourself. Confirm the address, eligibility, fees and network access
   only if correct, then choose **Start mining**. The single-use review
   expires within two minutes. Switching coins clears the form.
5. Watch **Accepted** and **Rejected** alongside the CPU hash rate.
   Check the provider’s account of credit under the same asset and address.
   An accepted share is a unit of work, not proof of a wallet payment.
   If login fails, check the address, ticker and provider before retrying.
   The provider uses legacy MATIC metadata for POL. The worker sends only
   the selected public ticker and never retries under an alias.
6. **Stop mining** stops only this session. **Pause** stops work on this
   PC and **Stop Compute** blocks all new Compute jobs. Closing a browser
   tab does **not** stop an approved session. Reopen Compute to check it.
   A hub restart does not restart mining. If contact is lost the worker
   has a 15-second heartbeat timeout. An unconfirmed stop still requires
   checking the PC. No automatic replay, scheduled mining or login startup.

The hub retains a summary of the last confirmed completion in the private
Compute directory, including the worker name, time, coin, CPU limits, last
speed and share counts. GPU trials retain the separate GPU result as well.
The summary excludes the address, masked tag and approval
ticket. Prior results do not authorize or automatically start a new session.

### Add a GTX 1060 to a POL session

Use a [dedicated desktop](#dedicate-a-desktop-to-randomx) with a current
[CPU pool grant](#prepare-or-revoke-a-worker), a GPU test grant and exactly
one NVIDIA GTX 1060 6 GiB. The GPU trial also requires Landlock ABI 6,
libseccomp and working NVIDIA sensors. Stop other jobs before setup.
Supply the original [WildRig NG 1.0.14 Linux archive](https://github.com/andru-kun/wildrig-ng/releases/tag/1.0.14).
Review the third-party miner before installing. Matching hashes establish
file identity, not trust in the publisher.

```sh
.venv/bin/python scripts/compute_dual_setup.py enable workshop \
  --wildrig /path/to/wildrig-ng-linux-1.0.14.tar.gz
```

This uses the existing operator SSH login. The installer checks the
archive and binary, installs only the executable and JARVIS helpers, and
creates an expiring GPU permission. An earlier CPU controller is saved
as `pool_session.py.before-dual` in the private worker directory when
upgraded. No mining job starts at setup, login or reboot.

- **Trial limits.** The GPU starts below 48 °C with less than 20% load
  and at least 640 MiB free. WildRig requests 30% of compute units. The
  setting is independent of the short 50% offline sample and does not
  cap watts. If the GPU reaches 75 °C, loses telemetry or drops below
  256 MiB free, GPU work ends. The CPU can continue for the remaining
  time. A failed initial safety check prevents starting the session.
  CPU faults, an invalidated permission, lost hub connection or operator
  stop end the combined session. There is no automatic retry.
- **Connections.** A loopback relay passes a single approved POL login to
  `quantus.unmineable.com:443` over TLS. It checks the hostname and the
  exact self-signed certificate observed from two PCs on both published
  TLS ports. The pin is local to the relay. A changed certificate blocks
  the GPU pending verification. The miner receives a temporary alias.
  Its separate HTTPS publisher check fetches the signed developer fee.
  We observed 0% during testing. A nonzero or missing fee stops GPU work.
  Linux restricts the miner’s file access and allowed TCP ports to DNS,
  HTTPS and the temporary relay port. Port restrictions alone do not
  limit destination IPs. Use a trusted, single-user worker.
- **Read the result.** Watch CPU and GPU speed and accepted and rejected
  counts separately. Only a pool acknowledgment for a submitted share
  counts as GPU acceptance. A successful local test or TLS connection
  does not prove the pool will issue usable jobs or credit work. The
  pre-session estimate covers CPU work only.
- **Estimate POL earnings.** In a running or completed POL session, click
  this button to check the [public calculator](https://unmineable.com/calculator?coin=POL).
  The hub requests two generic examples, 1,000 H/s of RandomX and 1 MH/s
  of Quantus. Your address and measured speeds stay out of these requests.
  JARVIS scales each result by your session’s last speed, then adds their
  estimated POL values. A stopped or failed GPU is excluded. Use **Hourly
  estimate → Refresh rates** for a fresh CAD price. The estimate assumes
  sustained work from zero balance. A single short trial will earn much
  less than the displayed daily rate.

To revoke the GPU permission, stop the session and run the following
command before changing the dedicated role or CPU pool permission.

```sh
.venv/bin/python scripts/compute_dual_setup.py disable workshop
```

This removes the GPU grant and the verified WildRig executable. The
CPU controller, GPU helper source and backup remain. Retry the same
command after a lost setup acknowledgment. Setup refuses unknown or
modified files. For a future worker upgrade, compare the installed
files against the previous release and preserve a private backup
before changing a verified source. Never overwrite unknown changes.

### Costs, minimums and privacy

- The provider currently lists [3 POL on Polygon PoS](https://unmineable.com/coins/POL)
  and [0.05 SOL on Solana](https://unmineable.com/coins/SOL). Different
  assets and addresses build separate balances. The pool advertises daily
  processing above the threshold. Small tests may never reach a payout.
  The provider controls unpaid credit. Check its inactivity and fee terms.
- **Hourly estimate → Refresh rates** updates both the XMR calculator and
  the pool form. To see a projection, run an offline RandomX test with the
  same worker and thread count. Gross CAD per hour uses 18 XMR per hour,
  the worker's fraction of estimated network speed and the public CAD price.
  The session estimate scales by duration. Hours from zero equal the native
  threshold times its CAD price divided by gross CAD per hour. The form
  ignores manual edits in the separate XMR calculator and hides estimates
  after one hour or if a required price is missing.
- Actual results depend on conversion, rejected work, downtime and costs.
  Platform charges may range from 1% to 10% under the provider terms.
  [XMRig](https://xmrig.com/docs/miner) defaults to about 1% developer
  time using a separate connection. The estimates are not pool balances.
- The full receiving address is held in memory for review and dispatch.
  It is excluded from the activity file, command line, session status and
  JARVIS chat. After confirmation the hub checks public coin metadata over
  HTTPS. The PC then sends its public address and fixed worker label to
  unMineable. Providers can observe public IP addresses. JARVIS does not
  query balances, sign transactions, send funds or manage the wallet.
- The port-443 RandomX endpoint presents a self-signed certificate.
  Its SHA-256 fingerprint was observed from both PCs and pinned on first
  use. This is not independent verification by a certification authority.
  A change must block the connection pending manual verification. The
  developer connection is separate. Landlock restricts outbound TCP to
  port 443. It does not authenticate destinations.

### Prepare or revoke a worker

Use an existing, trusted [RandomX registration](#enroll-a-pc) on Linux
x86-64 with a user systemd manager and Landlock ABI 4 or newer. Install
the optional mixed-case Polygon checksum dependency on the hub. The
worker setup uses the existing operator SSH login, backs up the worker
script and adds a separate expiring permission. It creates no new SSH
login, service at boot or public port.

```sh
.venv/bin/python -m pip install 'pycryptodomex==3.23.0'
.venv/bin/python scripts/compute_pool_setup.py enable workshop
.venv/bin/python scripts/compute_pool_setup.py check workshop
```

The check uses the restricted key, verifies local prerequisites and
passes no address. It does not test live pool acceptance. The extra
permission expires with the original worker key. To remove it or before
retiring the PC, stop the session and run the following command.

```sh
.venv/bin/python scripts/compute_pool_setup.py disable workshop
```

If a change loses its acknowledgment, retry the same command to resolve
its private pending record. An explicit disable removes the extra permit
while retaining ordinary offline tests. The previous worker source is in
`~/.local/share/jarvis-compute/worker.py.before-pool` on the PC.

## Enroll a PC

If a registered PC changed its address, follow
[Move a registered PC to Wi-Fi](AGENT_CLIENT.md#move-a-registered-pc-to-wi-fi).
Editing a registration by hand can invalidate role and Compute permissions.

Use a computer you own or administer. This version targets Linux with
Python 3.11+, a working user systemd manager, OpenSSH, CPU temperature
sensors and at least 6 GiB of available memory. GPU testing requires one
NVIDIA GPU, nvidia-smi, the OpenCL driver and at least 512 MiB of free VRAM.
Check that your ordinary SSH login already works with a trusted host key.
Only private IPv4 addresses are accepted. Run from the project root on the
hub. Replace the example name, login and address.

```sh
.venv/bin/python scripts/compute_hub.py add workshop user@192.168.1.20 --days 7 --label "Workshop PC"
```

Choose optional capabilities during enrollment. For example, add
`--gpu-copy` for a GPU test. For the offline RandomX test supply
`--randomx-binary /path/to/xmrig` with the extracted Linux static x64
executable from the [XMRig 6.27.0 release](https://github.com/xmrig/xmrig/releases/tag/v6.27.0).
The installer accepts only that pinned binary. It downloads nothing.
Leave out the flag to keep the executable off the worker. The API accepts no arbitrary
program, shell command or custom provider. Only the remote and laptop pool review
actions accept a public receiving address.

The setup command creates a unique SSH key on the laptop. It uses the
existing maintenance login to install the worker and back up the PC's
authorized_keys file. It adds one restricted, forced-command key with an
expiry of 1–30 days, default seven. Day-to-day operations use only the
restricted key. Choose **Refresh** to see the new PC. Registration sends a
telemetry check and starts no benchmark.

### Dedicate a desktop to RandomX

Use this optional role for a single-purpose desktop you can leave idle for
Compute. On a shared PC, each CPU job can use 2, 4 or 6 threads up to half
the logical CPU count. Dedicated mode adds 8, 10 and 12 threads for RandomX
when the PC has at least that many logical CPUs. A 12-thread desktop can
use all 12. Larger machines still stop at 12. Compression keeps the shared
limits. The same temperature, load and memory checks apply.

1. [Enroll the desktop](#enroll-a-pc) with `--randomx-binary`. Leave its
   Compute registration active. Finish any jobs and cancel queued tests.
   If this PC also runs an AI agent, pause it under **Settings → Computers**
   and wait for AI tasks to finish.
2. **On the desktop**, close any model servers. If you installed the
   [JARVIS agent](deploy/agents/README.md), record its current settings
   and then stop it and turn off automatic startup as its normal user.

   ```sh
   systemctl --user show --property=UnitFileState,ActiveState jarvis-agent.service
   systemctl --user disable --now jarvis-agent.service
   ```

   Skip these commands if the service was never installed. Setup checks
   that the service is inactive and either disabled or absent. JARVIS
   will refuse or stop dedicated RandomX work if it detects a running
   `llama-server`, `llama-cli` or `ollama` process.
3. **On the hub**, use the project folder and your usual operator SSH
   login. Replace `workshop` with the registered name.

   ```sh
   .venv/bin/python scripts/compute_dedicated_setup.py enable workshop
   ```

   Setup checks the existing enrollment and backs up any worker scripts
   it updates under `~/.local/share/jarvis-compute/` with the suffix
   `.before-dedicated`. It adds no keys, starts no jobs and leaves services
   unchanged. Offline tests work without a pool account or wallet.
   [Pool permission](#prepare-or-revoke-a-worker) and session approval
   remain separate.
4. Choose **Compute → Refresh** and look for **Worker · Mining only**.
   Under **Offline benchmark**, choose **RandomX**. With no measurements,
   the recommendation starts at the highest available count. After testing,
   JARVIS recommends the fastest recorded setting among the eligible counts
   for that worker name. On a 12-thread PC, compare 6, 8, 10 and 12 threads,
   letting the PC cool between tests. Check H/s and peak temperature.
   Retest if you reuse a name or change hardware. You can override the
   recommendation in either the test or pool form.

The role lasts until disabled or the original Compute registration expires.
While active, this hub reserves the desktop's private IP address across AI
registrations, even when Compute is paused. Another hub or programs launched
directly on the desktop remain outside that reservation.

#### Switch a dedicated PC

Choose **PC roles** or **My PCs**, then find the desktop. In Agents,
Model Chat, remote chat, Create image, Settings and Compute, supported
PCs can also offer a direct switch.

- **Load AI → Confirm AI** pauses Compute on this PC, starts its service and
  checks that the expected model answers before accepting work.
- **Unload AI → Confirm Compute** stops the model and returns to the earlier
  Compute settings. The global stop and per-PC pause stay in effect. No job
  starts automatically.
- **Stop Compute** leaves the role unchanged. After a failed change, check
  connectivity and refresh. Choose **Retry AI** if the service still needs
  to start. JARVIS holds new work until the PC confirms the role.

Finish active work before switching. Check both permission deadlines.
The earlier one can disable switching while other operations remain available.
The [basic pairing kit](ADD_PC.md) covers hardware readings and compression.
It does not grant a dedicated role, GPU jobs or pool access.

An operator prepares this once for an already dedicated, idle desktop.
The two unexpired registrations must name the same SSH account and PC.
Pause the AI registration and keep the Compute registration enabled.
The current switch supports a private standalone disabled
`jarvis-agent.service` with the standard worker command and no drop-ins.
Keep existing resource restrictions in place. For example, for Compute
device `workshop` and AI registration `helper`, run this on the hub.

```sh
.venv/bin/python scripts/compute_role_setup.py enable workshop helper
```

This backs up the previous worker when updating it, validates the service
and creates an expiring switch permission. It reuses the restricted
Compute key. The browser cannot choose a command, SSH target or service.
The switch expires with the first registration. Return to Compute before
expiry, changing keys or retiring the PC. To revoke only the switch, run
`.venv/bin/python scripts/compute_role_setup.py disable workshop` after
returning the PC to Compute. The separate GPU permission may remain in
place when switching roles. Permanent release of the dedicated role
requires the additional revocation steps below.

#### Return the desktop to shared use

Stop jobs and cancel schedules first. If enabled, [revoke the GPU permission](#add-a-gtx-1060-to-a-pol-session)
before disabling the dedicated role. With the PC online, run this command
**on the hub**, including after expiry if you are retiring the registration.

```sh
.venv/bin/python scripts/compute_dedicated_setup.py disable workshop
```

This releases the AI reservation and restores shared CPU limits for an
active registration. If remote removal is unconfirmed, retry when the PC
is idle and reachable before restoring AI work. The updated worker files
and any separate pool permission remain in place.

**On the desktop**, restore only the agent settings you recorded. Run
`systemctl --user enable jarvis-agent.service` if automatic startup was
enabled and `systemctl --user start jarvis-agent.service` if it was running.
For a still-valid AI registration, check and resume the PC under
**Settings → Computers** when ready.

### Disconnect or renew

Pause a worker temporarily in **Compute**. For permanent removal, stop any
running job first and wait for confirmation. [Revoke the GPU permission](#add-a-gtx-1060-to-a-pol-session)
if enabled. [Disable dedicated mode](#return-the-desktop-to-shared-use)
if applicable and revoke any extra [pool permission](#prepare-or-revoke-a-worker).
With the PC online, run the following command from the hub.

```sh
.venv/bin/python scripts/compute_hub.py remove workshop
```

Removal matches the exact key and permission. It removes that one key,
retires the scripts on the PC, deletes its permit and optional benchmark
binary and removes the hub's device credentials. It preserves other SSH
entries. To renew, remove the old registration and enroll again. Expiry
disables access even if the hub cannot reach the PC. If installation was
interrupted, check for a paused record before retrying. Never restore an old
authorized_keys file over newer entries.

## Isolation and limits

- The browser uses the local JARVIS web token. AI clients, team jobs and
  models have no Compute scope. Each workspace has its own registration,
  queue and controls. Using the same physical hardware can still cause load.
  Compute never unloads a model, changes GPU clocks or edits the AI worker.
- Hardware readings are fetched on demand and briefly cached. The hub samples
  again for job preflight. Missing readings appear as a dash. Private device
  keys, labels and recent results live under `$JARVIS_HOME/compute-hub`,
  normally `~/.local/share/jarvis/compute-hub`. Keep this directory private.
  Worker files live under `~/.local/share/jarvis-compute`. There is no new
  LAN or public listener. A combined trial briefly listens for one local
  miner connection on the worker’s loopback interface.
- Each offline test uses a transient user unit with low priority, a memory limit, a CPU
  quota and blocked network calls. Startup checks that sockets are denied.
  The worker enforces a 15-second renewable lease and hard runtime limits.
  A lost connection, expired permission or failed safety check ends a run.
  The host never automatically replays a start after a disconnect.
- The hub requires CPU load below 25% and CPU temperature below 60 °C before
  startup. The worker stops at 75 °C CPU temperature. GPU tests require
  initial load below 20% and stop below 256 MiB free VRAM. The copy test
  and Quantus baseline start below 65 °C and stop at 78 °C. WildRig has
  stricter limits of 48 °C to start and 75 °C to stop. Default hardware
  protections stay in place.
- Jobs run only within the requested limits. No login startup or automatic
  machine discovery is installed. The host never sends prompts, inbox content or
  files to workers as part of a benchmark.
