# Optional offline Python checks

Use this worker to run syntax checks or standard-library unit tests on a second Linux PC. It handles a copy of the Python files you explicitly select. This feature is for the owner. Model Chat guests and public web researchers cannot ask it to run code.

## Try one check

In **Compute → Check a Python project on another PC**, select **Choose files**. Pick the source files and their imports from the active workspace. For unit tests include the test files too. Select **Preview selection**, inspect the paths and review the files. Click **Send and run once** to send exactly that version. Stop Compute or pausing remote access revokes the pending preview. Each approved attempt records the selection digest, mode, file count and outcome in the local audit log. The laptop needs Ask permissions and the optional JARVIS_BUILD_CHECK service setting enabled.

For the operator CLI, preview the two files in an example project from the JARVIS source directory.

```sh
.venv/bin/python -IB deploy/build_check/client.py --mode test /path/to/project utils.py tests/test_small.py
```

The preview stays on this PC. Inspect the source files as well as the listed paths, sizes and fingerprints. Include every Python module the tests need. To send that exact set, repeat the command with `--approve` and the displayed digest. A change in mode, paths or content requires a fresh preview. Run with `--mode compile` to check syntax without importing the project.

- Select 1–64 UTF-8 Python files, up to 128 KiB each and 1 MiB combined. Use simple relative paths with letters, numbers, hyphens and underscores.
- Skip virtual environments, links, hidden directories, private information and credentials. The filter catches common sensitive names and literals. Review the files yourself because a pattern check can miss secrets.
- Test mode executes the selected `test*.py` modules and their imports with Python's `unittest`. Include the tests themselves. A run with zero executed tests, including a fully skipped suite, reports `no_tests`.
- The interpreter can import the project root, its `src` directory and the system Python standard library. There is no package installation. Choose another runner for projects that require third-party packages or fixture data.
- Output belongs to the selected code and may include private text. Treat it as untrusted. A passing result describes that particular test run. It cannot establish that the selected code is safe.

## Operating limits

One check runs at a time. The worker accepts only a health probe or one limited JSON file map and a fixed operation. The health probe compiles its own short in-memory program. It requires no project files.

Bubblewrap creates private user, process, network and mount namespaces. The interpreter, standard library and system runtime libraries are read-only. The sandbox has no host home directory, agent socket, project mount, SSH keys or network route. The workspace and temporary directory use separate 64 MiB memory filesystems. The worker passes source through an anonymous memory file. Temporary state is discarded when the sandbox exits. The worker does not store a project or transcript. The OS can still record service and authentication events.

The sandbox has a 25-second time limit and a 12 KiB output cap. The process limits include 1 GiB of address space per process and 20 CPU seconds per process. A missing sandbox, lost connection or unavailable remote host will not run the selected code directly on either host.

## Deployment reference

1. On Ubuntu amd64, verify `/usr/bin/python3` and a working `/usr/bin/bwrap` with user namespaces. Use a dedicated account named `jarvis-build` with a locked password and no administrator privileges.
2. Install `login.sh` as `login` with mode 0755, `worker.py` as 0644 and an empty `slot.lock` as 0644 in `/opt/jarvis-build` with mode 0755. Root owns every item and the account's SSH configuration. Pin the dedicated controller public key to `restrict,from="<controller-ip>",command="/opt/jarvis-build/login"`. Keep this identity separate from web research.
3. Limit the build account's systemd slice to two CPU equivalents and 4 GiB total RAM. The tested configuration targets `CPUQuota=200%`, `CPUWeight=20`, `MemoryHigh=3G`, `MemoryMax=4G`, `MemorySwapMax=0` and `TasksMax=48`. Verify that SSH sessions run in that slice.
4. On the laptop, use `~/.config/jarvis/build-check` with mode 0700. Store a dedicated `id_ed25519`, one verified `known_hosts` line with alias `jarvis-build` and key type `ssh-ed25519`, and `node.json` containing `{"enabled":true,"host":"<private-ipv4>","user":"jarvis-build"}`. All three files require mode 0600. Keep the laptop private key on that machine.
5. Confirm the built-in health probe and run a synthetic check before choosing real project files. To disable new connections, set `enabled` to false and revoke the dedicated public key.

Run the local synthetic tests from the repository root with `.venv/bin/python -IB -m unittest discover -s tests -p 'test_build_check_worker.py' -v`. Inspect the results for skipped tests on systems without working Bubblewrap namespaces.
