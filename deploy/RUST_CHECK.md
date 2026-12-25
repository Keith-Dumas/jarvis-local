# Check a Rust workspace draft

With a local model and approvals enabled, ask JARVIS to write a small
Rust 2021 program using the standard library and check that it compiles.
Review the file write and the compile request separately. The command
accepts exactly one relative `.rs` entry point.

```json
{"argv":["rustc","demo/main.rs"]}
```

JARVIS compiles and links a binary in a disposable Bubblewrap sandbox.
The compiler can read the workspace snapshot, including local modules.
The app never launches the binary. Only approved source writes persist.
Cargo, downloads, additional flags and user-supplied output paths are
unavailable for this check. The existing 512 MiB address-space limit,
20 CPU seconds, 8 MiB per file and network isolation apply.

## Choose an installation

JARVIS looks for `/usr/bin/rustc` first and requires `/usr/bin/gcc`.
If both are present, skip to verification. The app ignores shell PATH
overrides and rustup proxies under the user's home directory.

### Optional private installation on Ubuntu 26.04 amd64

Use a regular user account, the project root, Bash, the JARVIS virtual
environment and a configured Ubuntu APT archive. Prerequisites include
Bubblewrap with `--ro-bind-fd`, util-linux, GCC, binutils, libc development
files and libLLVM21. The procedure below uses
[APT download](https://manpages.ubuntu.com/manpages/resolute/en/man8/apt-get.8.html)
and checks the exact Ubuntu package hashes before extraction. It does not
run package installation scripts or change PATH. Allow about 700 MiB
for staging and 265 MiB for the installed compiler. A different package
version needs fresh verification.

```bash
(
  set -euo pipefail
  umask 077
  [[ $(id -u) != 0 && $(dpkg --print-architecture) == amd64 ]]
  [[ -x .venv/bin/python && -f src/jarvis/sandbox.py && -x /usr/bin/gcc ]]
  [[ ! -x /usr/bin/rustc ]]
  dest="$HOME/.local/share/jarvis-rust"
  [[ ! -e "$dest" && ! -L "$dest" ]]
  mkdir -p "$HOME/.local/share"
  work=$(mktemp -d "$HOME/.local/share/.jarvis-rust-stage.XXXXXXXX")
  trap 'rm -rf -- "$work"' EXIT
  v=1.93.1+dfsg-0ubuntu6
  (
    cd "$work"
    apt-get download "rustc-1.93=$v" "libstd-rust-1.93=$v" "libstd-rust-1.93-dev=$v"
    sha256sum --check <<'CHECKSUMS'
b9e85cdaa060bea3d41c776a457420acbc771601bec9bb4402dfa3b074bead7c  rustc-1.93_1.93.1+dfsg-0ubuntu6_amd64.deb
df63365a59b50263d9bc4d4d40f6d3b6ca86a1f08f6657e1209e6fef915b469d  libstd-rust-1.93_1.93.1+dfsg-0ubuntu6_amd64.deb
a66558d9699e5b0a636ee9d86c9ccf4c3f7416d85dbfb89ffded99ce0192571a  libstd-rust-1.93-dev_1.93.1+dfsg-0ubuntu6_amd64.deb
CHECKSUMS
    for pkg in rustc-1.93 libstd-rust-1.93 libstd-rust-1.93-dev; do
      dpkg-deb -x "${pkg}_${v}_amd64.deb" stage
    done
  )
  src="$work/stage/usr/lib/rust-1.93"
  target="$work/probe/.local/share/jarvis-rust"
  lib=lib/rustlib/x86_64-unknown-linux-gnu/lib
  mkdir -p "$target/bin" "$target/$lib"
  install -m 500 "$src/bin/rustc" "$target/bin/rustc"
  install -m 400 "$src/lib/"librustc_driver-*.so "$target/lib/"
  install -m 400 "$src/$lib/"*.rlib "$target/$lib/"
  install -m 400 "$work/stage/usr/share/doc/rustc-1.93/copyright" "$target/COPYRIGHT"
  HOME="$work/probe" PYTHONPATH=src .venv/bin/python -B - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from jarvis.sandbox import CommandSandbox
from jarvis.workspace import Workspace

with TemporaryDirectory() as directory:
    workspace = Workspace(Path(directory))
    workspace.write("main.rs", 'fn main() { println!("hello"); }')
    result = CommandSandbox(workspace).run(["rustc", "main.rs"])
    if result["returncode"] or result["stopped"]:
        raise SystemExit(result)
PY
  mv -T -n "$target" "$dest"
  [[ ! -e "$target" ]]
  echo "Rust compile check installed at $dest"
)
```

## Verify and remove

Run the checks from the project root. The compile test needs to pass
without a skip. It uses disposable files and no model.

```bash
PYTHONPATH=src:tests .venv/bin/python -B -m unittest -v test_sandbox_rust
```

Restart JARVIS when idle to refresh command availability. The tool policy
still controls approvals. To remove the private installation, move only
`~/.local/share/jarvis-rust` to a private backup folder and restart JARVIS
when idle. A system compiler, if installed, retains priority.
