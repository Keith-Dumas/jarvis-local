# Windows compatibility and rollout

**First target · Windows 11 x64 with Ubuntu on WSL 2.** The Linux application
still requires Linux. The separate Windows Check preview exercises a small
part of it before anyone installs the full application. This is an
experimental test. Windows and WSL compatibility still require a physical run.

## Start on the Windows desktop

1. Use a standard Windows account. Use a fresh, trusted Ubuntu instance
   with its own Linux user. Finish its first launch before testing. If you
   need WSL, follow [Microsoft's installation guide](https://learn.microsoft.com/en-us/windows/wsl/install).
   Existing Ubuntu users should keep their normal installations intact.
2. In the separate pilot folder, double-click **JARVIS Windows Check.exe**.
   Confirm only a disposable instance. The check recognizes the standard
   names Ubuntu, Ubuntu-24.04 and Ubuntu-26.04 on WSL 2. No administrator
   access is needed for the check. The preview is unsigned. If blocked,
   stop and inspect the source and checksums. Keep Windows protections on.
3. The check uses Ubuntu's Python 3.11 or later to import two fictional
   messages, detect a renamed ZIP and search for the right reply. It checks
   the actual request guard with valid and invalid credentials, host and
   origin. A separate temporary loopback listener tests Windows-to-Linux
   connectivity without exposing an application API. No model, keys from
   another installation, personal files, network downloads or installer
   are needed. The WSL instance may stay running after the test.
4. Keep just the final result and the reported amount of Ubuntu RAM.
   This test does not assess chat quality, GPU speed, browser behavior,
   native filesystem isolation or safe execution of generated code.

## What to build after the check passes

| Milestone | Evidence required |
| --- | --- |
| Windows browser, local Linux backend | A fresh private home, exact loopback URL, first launch, sample search, close, reopen and delete a fictional chat |
| Local model | First reply, abort, unload and reload on CPU. Repeat on NVIDIA, recording VRAM, peak RAM and tokens per second |
| Reliable launcher | Standard user, paths with spaces, second launch, occupied port, WSL unavailable, sleep and resume, explicit stop, no orphan server |
| Distribution | Side-by-side upgrade, rollback, removal without deleting a library, privacy scan and a signed installer before wide distribution |
| Native Windows support | Replace Linux locking, file descriptor operations, service control and the sandbox. Test each boundary independently before enabling its tools |

Keep the browser UI and the backend separate, as in
[Open WebUI Desktop](https://github.com/open-webui/desktop). Test a local
Windows engine separately, following [Ollama's Windows deployment](https://github.com/ollama/ollama/blob/main/docs/windows.mdx).
The first WSL test keeps inference in Linux. Under default NAT the reverse
path to a Windows service differs from reaching a Linux server from Windows.
A [Windows and Linux CI matrix](https://github.com/ollama/ollama/blob/main/.github/workflows/test.yaml)
can check both builds. A hosted runner cannot replace a physical WSL test.
[GitHub documents the limitations of nested virtualization](https://docs.github.com/en/actions/concepts/runners/github-hosted-runners).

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

## Full application trial after Windows Check

1. Record [WSL versions](https://learn.microsoft.com/en-us/windows/wsl/basic-commands)
   with `wsl --version` and `wsl --list --verbose` in PowerShell. Use a new
   Ubuntu WSL 2 instance. Keep test data in its own Linux home directory.
   Review [Windows drive permissions](https://learn.microsoft.com/en-us/windows/wsl/file-permissions)
   and [Windows interoperability](https://learn.microsoft.com/en-us/windows/wsl/wsl-config).
   Use fictional data only. Host drives and executables can be reachable.
2. Keep the extracted source on the [Linux filesystem](https://learn.microsoft.com/en-us/windows/wsl/filesystems). Inside Linux, try `python3 install.py --dry-run`. Record missing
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
5. Compare visible memory with the physical host. WSL 2 defaults to half the physical memory under [the default configuration](https://learn.microsoft.com/en-us/windows/wsl/wsl-config). Follow [NVIDIA's WSL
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
