# Windows readiness plan

**3.3 supports Linux.** The first Windows milestone is a disposable WSL 2
experiment. Native installation and WSL compatibility are unverified.
Keep a working Linux installation and its keys separate.

## Why the Linux installer stops on Windows

- [Installation](install.py) expects Linux. The [server](src/jarvis/web.py)
  uses Unix locking. [Workspace writes](src/jarvis/workspace.py) depend on
  Linux path resolution and atomic replacement.
- [Code checks](src/jarvis/sandbox.py) need Linux process limits and isolation.
  Leave code execution disabled on a new platform until independent tests
  cover filesystem escape, network denial, timeouts and process cleanup.
- The worker kits assume Linux accounts and OpenSSH. The AI kit also uses
  systemd user services. [Windows OpenSSH](https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh-server-configuration)
  has different permissions and shell defaults. A Windows SSH login alone
  cannot run the Linux worker setup.

## First compatibility test

1. Record [WSL versions](https://learn.microsoft.com/en-us/windows/wsl/basic-commands)
   with `wsl --version` and `wsl --list --verbose` in PowerShell. Use a new
   Ubuntu WSL 2 instance. Keep test data in its own Linux home directory.
   Review [Windows drive permissions](https://learn.microsoft.com/en-us/windows/wsl/file-permissions)
   and [Windows interoperability](https://learn.microsoft.com/en-us/windows/wsl/wsl-config).
   Use fictional data only. Host drives and executables can be reachable.
2. Inside Linux, try `python3 install.py --dry-run`. Record missing
   prerequisites. Check the user service manager before testing any worker.
   Microsoft documents [systemd support in WSL](https://learn.microsoft.com/en-us/windows/wsl/systemd).
3. Test a clean install, the offline demo, then a CPU-only model. Use the
   exact private browser link printed by JARVIS. Keep the hub bound to
   `127.0.0.1`. Verify authentication, origin checks, chat deletion,
   keyboard shortcuts and reconnect after sleep. Never publish the link.
4. Start with local operation. [WSL networking](https://learn.microsoft.com/en-us/windows/wsl/networking)
   can prevent a second PC from reaching the guest. Validate networking and
   host identity separately. Leave router forwarding off. Do not disable
   firewalls or weaken SSH checks to make the test pass.
5. Compare visible memory with the physical host. Follow [NVIDIA's WSL
   guidance](https://docs.nvidia.com/cuda/wsl-user-guide/index.html).
   Verify GPU use in the inference log and measure actual throughput,
   context, memory pressure and unload behavior on the same prompts.
6. Reproduce the [Linux failure cases](TESTING.md). Check upgrade, rollback
   and removal without affecting Windows files. Document any unsupported
   feature before inviting another tester.

## A small optional setup assistant

Keep the prerequisite checker deterministic and usable without a model.
It can report missing software, free RAM, VRAM and the next supported step.
A future local model could explain a redacted report in everyday language.
It should receive no keys, paths, account names, chat text or raw logs.
Offer the same choices without AI. Keep installations, account permissions,
network changes and host verification under explicit user control.
