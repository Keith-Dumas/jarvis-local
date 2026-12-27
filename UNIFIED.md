# One JARVIS on Linux

[Install and try the sample](GETTING_STARTED.md) · [Set up optional tools](OPTIONAL_SETUP.md) · [Full guide](USER_GUIDE.md)

Start on **Home**. Choose **Personal chat** to keep a conversation, **Model Chat**
to compare temporary answers, or **Build software** to create files. Press
**Ctrl+K** to find a feature by name or **?** for help. On a narrow screen,
open the menu at the top left.

## Change what is running without leaving your work

On narrow screens the **PCs** button may show just a computer icon beside
**Load** or **Unload**. On Home, choose **My PCs**. In Agents, Compute or
Model Chat, choose **PC roles**.

| What you need | Where to click | What happens |
| --- | --- | --- |
| Use local Qwen | **Load** in the top bar | Starts the installed laptop model. In Chat your selected native model takes priority when nothing is running. Sending can also load it. |
| Free the laptop GPU | **Cancel** during startup or **Unload** when ready | The app releases the local runner. Finish an active task first. If another tab changed the model, check the new button. |
| Change a PC’s job | **PCs**, **My PCs** or **PC roles** | The controls open over your current page. Choose a registered PC and check its role. **Done** returns you to your draft. |
| Reuse a dedicated PC for AI | **Load AI → Confirm AI** | Pauses its Compute role and checks the model. **Unload AI → Confirm Compute** returns the PC without starting a job. |
| Stop a server model | **Stop AI** on a managed server | Leaves independent services available. **Start AI** runs a fresh check. **Pause** on an ordinary worker only blocks dispatch. |
| Set up a new PC | **Add PC** | Pick AI, document checks or a hardware and compression test. [See what you need](ADD_PC.md). |

Use **Ctrl+K** and type **My PCs** or **Add PC** to open controls from a
workspace. A PC needs the corresponding permission before a switch is offered.
See [paired roles](COMPUTE.md#switch-a-dedicated-pc) and
[optional system service control](deploy/pc_power/README.md).
Confirmation and password prompts keep their own controls.

## Navigation map

| I want to | Open | Next step |
|---|---|---|
| Find a specific message | **Ctrl K → Search messages** | Opens Library search. Enter the text to look for in your imported data. |
| Search the web | **Ctrl K → Web search** | Opens a blank query. Your chat draft stays separate. Check the query before sending. |
| Search my files | **Library → Browse → Search** | Enter a phrase and open a result to check its source. Text search works without a model. |
| Import an export | **More tools → Inbox** | Check the watched folder before scanning. See [supported exports](EXPORT_GUIDE.md). |
| Ask about a record | **Chat → Inbox** | Find a passage, attach it to your question and review the selection before sending. |
| Find a model for this PC | **Home → Choose model** | Pick a goal and check the suggested model and quant. **Use in chat** keeps your draft. |
| Change models | **Settings → Choose model** | Refresh availability. Pick an installed model under the message box in **Chat**. |
| Change reply length | **Chat → Tokens** or **Model Chat → Laptop tokens** | The reply shares the context window with the prompt. Use **Settings → Token limits → Check hardware** for an estimate. |
| Compare models | **Model Chat → Together** | Select one or two paired PCs. **Independent** shows each reply. **Parallel** adds a laptop summary. Choose **Save text** before closing to keep a copy. |
| Give devices a task | **Agents** | Check **Task route**, then the recipients. **Run task** asks for a response. |
| Create and find files | **Home → Build software** | Describe the program, choose **Build here → Start build** and review proposed saves. Return to **Home → My builds** to [find the saved project](AI_APPS.md). |
| Make images, videos or comics | **Create image** | Enter a prompt or open the [full editor](STUDIO_EDITOR.md) for video, comics and photo editing. |
| Start a mod or scene | **Home → Minecraft mods** or **Home → Start a project** | Create a [private mod](MINECRAFT_MODS.md) or [export a 3D scene](SCENE_EXPORT.md). |
| Use text from another app | **Home → Ask anywhere** | [Preview a selection or file](ASK_DESKTOP.md). With the GNOME helper installed, try **Super+Alt+J**. |
| Let a friend try the models | **Share with friends** | Set a separate guest password, start sharing and copy the guest link. **Stop sharing** ends access. |

**More tools** groups **Projects**, **Memory** and **Learning** together.
It also holds **Compute**, **Security**, **Activity**, **Appearance** and
shortcuts to the inbox, models, token limits and tool permissions. If a tab is
missing in **Library** or **Settings**, use the group selector above the tabs.

## What needs extra setup?

- **Personal chat** works with [local Ollama models](MODEL_TOOLS.md).
  **Model Chat** and **Build here** need the native Qwen runner.
  **Together** runs independent models. The experimental **Shared model**
  mode needs a separate three-PC configuration.
- Run `python3 -IB scripts/setup_extras.py doctor` from the project folder
  to check the desktop helper, project kits and compatible services.
  [Optional setup](OPTIONAL_SETUP.md) explains which components you need.
  Missing extras do not prevent library search.
- **Share with friends** needs a guest service. Keep your private owner link
  to yourself. Send the guest password separately. Guests can use the
  models while sharing is active, and the owner can [view active guest chats](USER_GUIDE.md#share-with-friends).
  Closing the controls leaves sharing running.
