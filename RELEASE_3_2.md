# JARVIS Local 3.2.0

This Linux prototype brings software projects, private Minecraft recipes
and saved builds together on Home. You can try the recipe builder without
a language model if the local compiler kit is installed.

## Start here

1. **Home → Minecraft mods**. Choose the exact game and loader for your
   test profile. Select **Build example**, then **Show in folder**.
   Try gravel and a stick in two slots for two flint. The generated JAR and
   profile ZIP are two ways to install the same mod. Use one of them.
2. **Home → My builds → Edit mod**. Change the recipe and rebuild into a
   fresh folder. **Ask JARVIS to edit** prepares a request you can revise
   before sending. Read the [workshop guide](MINECRAFT_MODS.md) for the
   required JDK and loader files, adding a dependency and testing in a new world.
3. **Home → Build software**. Describe a small program and its expected
   result. Choose **Build here**, check the proposed files and review
   the result. If you edit files during a check, run it again on the new version.
4. **Chat → Tokens**. Choose a preset or type your own limits. The
   **Maximum** preset for native laptop Qwen allows up to 1,048,576 total
   tokens and up to 65,536 reply tokens. Above 32,768 reply tokens, Qwen
   can reduce the output allowance for the current turn to fit the input
   and memory available at launch. A prompt that cannot fit still needs
   shortening. A high limit can increase startup time and memory use.
   Choose **8K reply** for everyday questions. Other local models keep a
   separate allocation. Paired computers keep their own limits.

## Delete a personal chat

Open the saved conversation in **Chat**. Choose **Delete chat** next to
**Rename**, then confirm. If the conversation changed in another window,
reopen it and check the latest messages first. Finish any running reply
before deleting. There is no undo in the active library.

Deletion removes the conversation title and messages, turn details,
ratings and chat-specific tool arguments and results from this library.
It clears the matching local Qwen prompt cache. The security audit can
retain when a tool ran, its name and whether it succeeded.

A chat and a separately saved item have different lifetimes. Review
approved facts under **Memory**. Check any exports, previously generated
files, training datasets, trained adapters and backups separately.
Restoring an older backup can restore a deleted chat. An outside provider
may also retain information you sent to it. This control cannot guarantee
forensic erasure from storage or remove copies in other apps.

## What the workshop supports

| Loader | Minecraft Java versions |
| --- | --- |
| Forge | 1.20.1, 1.21.1, 26.2, 26.4.1 |
| Fabric | 1.20.1, 1.21.1, 26.1, 26.2 |

The workshop builds a starter class, shapeless item recipes and a private
launcher profile. It can inspect legacy Forge `mcmod.info` metadata, including
1.12.2. Building legacy mods and testing a full game world require separate
tools. The archive inspector reads metadata without running the uploaded mod.

## Performance on one development machine

These are elapsed medians for specific operations under local test conditions.
They do not measure model intelligence or generation speed.

| Operation | Before | After |
| --- | ---: | ---: |
| Rebuild a Forge recipe with unchanged starter Java | 569 ms | 1.58 ms |
| Rebuild a Fabric recipe with unchanged starter Java | 620 ms | 4.08 ms |
| Select source files for agent checks | 11.18 ms | 1.78 ms |
| Select Python files for a remote check | 13.66 ms | 2.40 ms |
| Use the chat box after a reply is saved, with a simulated 250 ms sidebar delay | 261 ms | 10.5 ms |

Recipe timings used six warm edits per loader after compilation. The
bounded cache holds up to 16 verified starter classes in the running
process. Edits to Java still go through the compiler. All 16 JARs and 16
profile ZIPs in the comparison matched the original bytes. File selection
used 61 alternating comparisons in a synthetic project with 1,800 images
and 20 Python files. The [chat benchmark](scripts/benchmark_chat_stream_ui.py)
uses a simulated stream. The input now becomes available as soon as the
answer is saved, while the sidebar finishes updating.

## More tools

- [Ask from another app](ASK_DESKTOP.md) with an explicit text preview.
- [Export 3D scenes](SCENE_EXPORT.md) or [connect an existing studio](STUDIO_EDITOR.md).
- [Optional setup](OPTIONAL_SETUP.md) explains prerequisites for the private
  owner interface and separate guest service. No guest site is started by default.
- [Install and upgrade](GETTING_STARTED.md) or read the [previous release notes](RELEASE_3_1.md).
