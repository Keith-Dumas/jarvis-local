# Private Minecraft mods

Open **Home → Minecraft mods** or press **Ctrl K** and search for **Minecraft**. The workshop is also available under **Start a project**. The workshop is for Minecraft Java Edition. Forge and Fabric load mods. CurseForge manages profiles and downloads. Pick the loader your game profile uses.

## Try a first mod

1. Choose your exact game and loader. Give the mod a name. JARVIS suggests an ID such as `field_kit`. Each mod in a profile needs a different ID.
2. Click **Build example** for a working recipe to try. One gravel plus one stick produces two flint. To change it first, choose **Edit example**, adjust the recipe and click **Build private mod**. **Build empty starter** creates a Java project with no recipes.
3. Use **Show in folder** to find the project. Look for the JAR next to `PrivateMod.java`. You can also use **Copy JAR path** or **Copy ZIP path**. The profile ZIP includes the same JAR and a launcher manifest. Pick one installation method.
4. Use a separate profile and a new world. In CurseForge, use **Import → Import Profile .zip → Choose .zip file**, select the ZIP and verify the game and loader before playing. In [Prism Launcher](https://prismlauncher.org/wiki/getting-started/download-modpacks/), choose **Add Instance → Import → Browse** and select the same ZIP. Alternatively, create a matching test profile in either launcher and put the JAR in its `mods` folder. Keep only one copy of each mod ID.
5. In the game, try the ingredients in separate crafting slots. The order does not matter. If you changed the recipe, check the item IDs with **F3 + H** and confirm the output fits the item’s stack size.

The first launch of a new profile may need the internet to install the game or loader. Keep backups of existing worlds. Review the source and dependencies before running any mod. If it fails to load, return to your original profile. To remove a test, close the game and remove the test JARs from that profile, starting with the add-on.

## Extend an existing mod

1. Start a new project and open **Add to another mod or check a pack**.
2. Choose the original mod’s JAR. JARVIS checks its metadata locally. If there is only one matching supported release, a new project selects it. Verify the game, loader and mod version against the author’s requirements. Some version ranges require manual review.
3. Choose the base mod and click **Use this mod ID**. Give your add-on a different ID. A CurseForge pack ZIP can identify the loader, game and catalog entries. Select the actual mod JAR to get its Java mod ID.
4. Click **Add recipe**. Type comma-separated IDs. Short names like `gravel` expand to `minecraft:gravel`. Include the prefix for modded items, such as `example:ink`. Repeat an ID to require another ingredient slot. You can use `minecraft` items and items registered under the selected mod’s ID. Up to 16 shapeless recipes fit in each project, with one to nine input slots per recipe.
5. Build the add-on. Put the new JAR alongside the original mod and its required dependencies in a matching test profile. JARVIS declares a dependency and leaves the original alone. The add-on does not include the base mod or download anything.

To change your own project, use **Chat → My builds → Edit mod**. Rebuilding creates a fresh folder. **Ask JARVIS to edit** prepares an unsent request about the Java source. Review its changes and rebuild from the copy with the edited `PrivateMod.java`. Keep the mod ID, package, class and loader entry point intact. To change game version or loader, start a new project.

## What works offline

| Loader | Minecraft Java targets | Compile libraries |
|---|---|---|
| Forge | 1.20.1, 1.21.1, 26.2, 26.4.1 | 47.4.32, 52.1.22, 65.1.10, 68.0.2 respectively |
| Fabric | 1.20.1, 1.21.1, 26.1, 26.2 | Fabric Loader 0.20.1 |
| Legacy Forge, including 1.12.2 | Metadata inspection of supported `mcmod.info` files only | No build target |
| NeoForge | Metadata inspection only | No build target |

Older Forge mods need a matching development kit. A legacy file check shows the available metadata and keeps the current project settings intact. Use **Clear check** before building for a supported version.

The private workspace stores the recipe settings, Java file, JAR, instructions and any profile ZIP. JARVIS accepts a selected JAR or ZIP up to 512 MiB. It reads bounded metadata from a temporary file, without installing or running the uploaded code. It never adds the selected archive to the Inbox. Only the signed-in owner app can access these actions. Nothing is published to CurseForge.

The compiler uses a local JDK 25 with Java release targets 17, 21 or 25, pinned loader libraries and a network-isolated Bubblewrap process. See [the compiler](src/jarvis/mod_compile.py) for paths, hashes and versions. The compiler checks Java and the workshop builds loader metadata and recipe files. It cannot verify a mod’s item registry, interactions with other mods, in-game behavior or a third-party API. For blocks, entities, events and custom Java integrations, use the matching full development kit and the original author’s documented API. This workshop does not decompile, patch or redistribute someone else’s mod.

## What was verified

A fresh, isolated Prism Launcher 10.0.5 profile imported the private **Field Kit and Ink** ZIP with Minecraft Java 26.2 and Forge 65.1.10. Both the base mod and its add-on landed in the profile’s mods folder byte-for-byte. The test had no signed-in account or access to personal saves.

In a separate offline process, Minecraft Java 26.2's actual recipe decoder and crafting grid accepted the packaged recipes in either slot order. Gravel and a stick yielded two flint. Charcoal and paper yielded two black dye. Leaving out one ingredient failed for both, as expected. The test also checked the two Forge entry point IDs. It did not start a Forge world or test interactions with other installed mods.

To repeat the recipe test with the installed standard Minecraft Java 26.2 client, JDK and Forge workshop files, run the following command in the project directory. It builds fresh examples in temporary storage. It never loads a third-party mod or user save.

```sh
.venv/bin/python -B tests/live_mod_crafting.py
```

### Check the workshop interface

With Playwright and Chromium installed in the development environment, run the following from the project folder. The regular test uses a fixture compiler. The optional second run uses the installed JDK and pinned loader libraries. Both use temporary workspaces, a simulated clipboard and a simulated desktop folder opener. Neither opens a game or a real profile.

```sh
.venv/bin/python -B tests/browser_mod_workshop.py
JARVIS_TEST_LOCAL_COMPILER=1 .venv/bin/python -B tests/browser_mod_workshop.py
```

## Reference

- [Forge downloads for 26.2](https://files.minecraftforge.net/net/minecraftforge/forge/index_26.2.html) and [mod descriptors and dependencies](https://docs.minecraftforge.net/en/latest/gettingstarted/modfiles/)
- [Fabric loader metadata and dependencies](https://docs.fabricmc.net/develop/loader/fabric-mod-json)
- [CurseForge profile creation](https://support.curseforge.com/support/solutions/articles/9000196904) and [private ZIP imports](https://support.curseforge.com/support/solutions/articles/9000198501-exporting-and-importing-modpacks)
