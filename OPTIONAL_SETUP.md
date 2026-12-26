# Choose optional JARVIS tools

Install [JARVIS Local](GETTING_STARTED.md) first. Keep the checkout. Run each command you need in its top directory as your own Ubuntu desktop user. The optional setup is separate from the core installer.

**Start with a check.** This looks for local tools and files. It does not install anything, contact a guest, start servers or load models.

```sh
python3 -IB scripts/setup_extras.py doctor
```

It is fine to leave extras missing. The command returns a nonzero exit code if any requested component is missing or needs attention. Check just one by adding its name, for example `doctor minecraft`.

| Want to… | Component | What gets installed | Where to use it |
|---|---|---|---|
| Use text from mail or a browser | `ask` | GNOME launcher and a free shortcut | **Ask anywhere**, or Super + Alt + J |
| Build a mod | `minecraft` | Private JDK copy, pinned Fabric and Forge compile libraries, editable starter | **Start a project → Open mod workshop** |
| Make a scene | `blender` | Blender and an original editable scene | **Start a project** |
| Use an existing Frame Studio installation | `studio` | On-demand user service definition | **Create image** and advanced editing |
| Manage an existing guest gateway | `guest` | On-demand user relay definition | **Share with friends** |

## Ask on the desktop

Requires GNOME, system Python with PyGObject, GTK 4.10+ and libadwaita 1.5+. Keep the checkout and its scripts owned by your account, with no group or world write access. Launch the setup from your signed-in GNOME session.

```sh
python3 -IB scripts/setup_extras.py install ask
python3 -IB scripts/setup_extras.py doctor ask
```

If a shortcut conflicts, the launcher can still work from Applications. Follow the [desktop guide](ASK_DESKTOP.md) to choose another key. The helper requires a running JARVIS instance with local agent access. The standard checkout installer uses `.venv` directly under the checkout. A standalone wheel elsewhere cannot infer where you keep the helper.

## Mod and scene starters

Choose one or both of these on Linux x86-64. **Only `--fetch` enables network downloads.** Blender is a large package. Allow several GiB of free space for staging. The Java kit needs a full trusted OpenJDK 25 distribution, Bubblewrap and util-linux. The default JDK source is `/usr/lib/jvm/java-25-openjdk-amd64`. Supply `--jdk /path/to/jdk-25` for another installation. Keep any system components linked by your JDK installed.

```sh
python3 -IB scripts/setup_extras.py install minecraft --fetch
python3 -IB scripts/setup_extras.py install blender --fetch
```

The script checks SHA-256 before opening each vendor archive and builds both starter examples on the machine. Use Python with `tarfile.data_filter` support for the Blender download. Existing tool directories are preserved. The scripts check ownership, permissions and executable locations. Only reuse existing Blender and Java installations you trust. Builds, saved scenes and worlds stay separate. No game, game account or game loader installation is included. See [private Minecraft mods](MINECRAFT_MODS.md).

For an offline installation, replace `--fetch` with `--cache /path/to/vendor-files`. Place these files in that folder using the exact names. No fallback download occurs.

| Archive source | Relative file in cache |
|---|---|
| [Blender 5.2.6 Linux x64](https://download.blender.org/release/Blender5.2/) | `blender-5.2.6-linux-x64.tar.xz` |
| [Fabric 0.20.1](https://maven.fabricmc.net/net/fabricmc/fabric-loader/0.20.1/) | `fabric-loader-0.20.1.jar` |
| [Forge 1.20.1](https://maven.minecraftforge.net/net/minecraftforge/javafmllanguage/1.20.1-47.4.32/javafmllanguage-1.20.1-47.4.32.jar) | `forge-libs/1.20.1-47.4.32.jar` |
| [Forge 1.21.1](https://maven.minecraftforge.net/net/minecraftforge/javafmllanguage/1.21.1-52.1.22/javafmllanguage-1.21.1-52.1.22.jar) | `forge-libs/1.21.1-52.1.22.jar` |
| [Forge 26.2](https://maven.minecraftforge.net/net/minecraftforge/javafmllanguage/26.2-65.1.10/javafmllanguage-26.2-65.1.10.jar) | `forge-libs/26.2-65.1.10.jar` |
| [Forge 26.4.1 language library 68.0.1 used by 68.0.2](https://maven.minecraftforge.net/net/minecraftforge/javafmllanguage/26.4.1-68.0.1/javafmllanguage-26.4.1-68.0.1.jar) | `forge-libs/26.4.1-68.0.2.jar` |

The expected hashes are in [the compiler](src/jarvis/mod_compile.py) and [the installer](scripts/setup_extras.py). A failed checksum stops installation. Get a fresh copy from the publisher.

## Connect optional companion services

These commands install a user service **only**. They do not install the companion application, weights, SSH credentials, tunnel, account settings or a public link. They leave existing services untouched. Neither command enables startup at login. Use the corresponding owner control to start a job or sharing session once setup is complete.

**Frame Studio** requires a trusted compatible installation at `~/.local/share/frame-studio` with its server, Python environment, ComfyUI and models. For a different directory under `~/.local/share`, pass the directory name with `--studio-folder`. Use the [Studio bridge installer](deploy/studio/install.py) for a compatible installation that needs the owner editing integration. Keep Studio bound to loopback.

Check bridge compatibility first. Adjust the path if you installed Frame Studio in a different folder. Wait until the editor is idle and back up its sources before applying the bridge.

```sh
python3 -IB deploy/studio/install.py --root "$HOME/.local/share/frame-studio" --dry-run
python3 -IB deploy/studio/install.py --root "$HOME/.local/share/frame-studio"
python3 -IB scripts/setup_extras.py install studio
systemctl --user daemon-reload
python3 -IB scripts/setup_extras.py doctor studio
```

If the Studio service was already running, finish active jobs first. Apply the bridge when idle with `systemctl --user restart frame-studio.service`. New installations can wait for the first owner image request.

The [editor guide](STUDIO_EDITOR.md) explains the owner-only panel. To exercise the one-use handoff and model locking, run the following from the JARVIS checkout with the Studio Python environment.

```sh
"$HOME/.local/share/frame-studio/venv/bin/python" -B deploy/studio/test_bridge.py
```

**Guest Model Chat** requires a trusted controller and relay installed at `~/Desktop/model-chat`, the system Python Tk bindings, SSH and a separately configured, restricted gateway. Verify your own gateway and its guest-only permissions before sharing. The site only needs the relay, your chosen guest password and the selected inference workers. Keep the owner app, its keys, personal library and working directories off the public gateway.

```sh
python3 -IB scripts/setup_extras.py install guest
systemctl --user daemon-reload
python3 -IB scripts/setup_extras.py doctor guest
```

A successful service check verifies local prerequisites. It does not check model quality, GPU capacity, remote host keys, passwords or connectivity. Test locally first. Starting a guest session is a separate decision in **Share with friends**.

## Upgrade or remove one component

Use `upgrade` in place of `install` to fill missing assets on a 3.1 checkout. The command keeps existing files and checks the installed loader hashes. If a version conflicts, keep your changes and resolve the mismatch before retrying. Setup never replaces a conflicting file. Before moving your checkout, remove the shortcut from the old checkout and reinstall it from the new one.

```sh
python3 -IB scripts/setup_extras.py upgrade minecraft --fetch
```

To uninstall a managed component, run a separate removal command.

```sh
python3 -IB scripts/setup_extras.py remove minecraft
```

Replace `minecraft` with the component you wish to manage. The installer keeps user-only receipts under `~/.local/state/jarvis-extras`. Removal checks each recorded item and leaves edited installations in place. Unmanaged dependencies, existing 3.1 kits, your JARVIS database, workspace copies, game profiles and model files are outside the removal list. The shortcut uses GNOME’s separate matching-launcher checks.

Finish any running job or guest session before removing a managed service. If you added the Studio bridge, use the same bridge command with `--remove` to undo it separately. Use `systemctl --user daemon-reload` afterward. Removing the unit retains the external application and all of its settings.

## Reproduce the checks

The unit checks run in disposable homes with synthetic dependencies. The wheel check uses already installed Python packages. The Linux namespace test requires the installed starter toolchains, GNOME bindings and Bubblewrap support. It mounts tools read-only, uses a temporary account without network access and a separate settings backend, and removes the test environment when it exits.

```sh
.venv/bin/python -IB -m unittest discover -s tests -p test_optional_setup.py
.venv/bin/python -IB scripts/verify_fresh_install.py
python3 -IB scripts/verify_extras.py
```
