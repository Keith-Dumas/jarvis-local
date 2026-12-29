# Windows support

**Want to chat?** Use the [Windows Chat and Ollama guide](WINDOWS.md). The chat preview opens in your normal browser on Windows 11 x64. It uses a local Windows installation of Ollama. The setup is graphical and requires no WSL.

## What works in the chat preview

- Detect Ollama, request a starter download and select compatible installed chat models.
- Load automatically, send and stop a reply, switch chats, delete a chat and unload.
- Run a short answer check and save timing and memory numbers without conversation text.

## What still needs testing

A Windows compatibility test on Linux checked program startup and the browser handoff. The browser walkthrough used simulated hardware. Separate Linux CPU tests exercised local Ollama. A physical Windows 11 run with a real graphics driver is still needed. No Windows GPU speed is claimed.

The full Linux app includes a searchable library, saved chats, PC workers and build tools. These need separate Windows work. The older WSL experiment was a private engineering check. It is not a user download.

[Full application engineering plan](WINDOWS_ENGINEERING.md)

## How the preview was checked

| Check | Result |
| --- | --- |
| Local request handling and model controls | 11 automated tests passed, including cancellation, concurrent requests and incorrect session keys. |
| Browser walkthrough | Passed at 1280, 800 and 320 pixels wide using simulated responses. Includes failed replies and recovery. |
| First use on a clean model installation | Chromium connected to an isolated Linux CPU build with Ollama 0.34.0. It downloaded the official Qwen 3.5 2B, loaded it, answered the test and a normal question, saved the report, reopened and deleted a chat, unloaded and quit. |
| Packaged Windows executable | Started under Wine 11 and requested a private browser tab. A test receiver verified the handoff. |
| Offline reading | The illustrated guide loaded from the extracted ZIP with networking disabled. |

These checks used test data. They do not measure Windows performance or verify the Windows Ollama installer. A short answer check cannot rank models.
