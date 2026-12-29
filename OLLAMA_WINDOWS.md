# Your first local AI reply on Windows

**You can do this today with the free Ollama desktop app.** If you already have the JARVIS Windows Chat ZIP, [start with the illustrated JARVIS guide](WINDOWS.md). You only need one copy of Ollama.

## 1. Install the app

1. In Windows 11, open **File Explorer → This PC**. Aim for **10 GB free** on your main drive for the installer, app and one small model.
2. [**Download OllamaSetup.exe from Ollama**](https://ollama.com/download/OllamaSetup.exe). If you use the [download page](https://ollama.com/download/windows), select **Windows → Download manually**. Skip the code at the top of the page.
3. Open **Downloads**, double-click **OllamaSetup.exe** and select **Install**. Use the default location. Keep Windows security protections on.
4. Open **Start**, type **Ollama** and choose the app. Look for the chat window. If you only see a small icon by the clock, open Ollama from the Start menu again.

## 2. Pick the AI

In the chat window, open the model picker beside the message box. Search for **qwen3.5**. The colon and number below are part of a model's name. You can paste the name in the model search field.

| Which one? | Use it when… |
| --- | --- |
| **qwen3.5:2b** | Start here for general chat and a quick hardware check. |
| **qwen3.5:0.8b** | You have little space or the first model is slow. Check its answers carefully. |
| **qwen3.5:4b** | You want to try a larger model after the first one works. Expect another download and more memory use. |

Select a **local** model. A cloud option runs on someone else's servers. If you see a request for a subscription or sign-in to run a model, go back and check your selection. You can use local chat without a paid account. Leave web search off for this test.

## 3. Send your first question

1. Enter **What is 12 plus 7? Answer with just the number.** in the message box and select **Send**.
2. Allow the model download when prompted. If the download starts as soon as you select the model, let it finish first.
3. Look for **19**. The first reply can take longer while the computer loads the model.
4. To check local operation, disconnect from the internet briefly and ask **What is 8 plus 4?** Look for **12**. Reconnect when finished.

## 4. Use it again

- **Tomorrow** — open Ollama from Start and select the installed model. Your PC keeps downloaded model files between launches.
- **In JARVIS Windows Chat** — leave Ollama running, open **JARVIS Chat.exe** and choose **Check again** or **Refresh models**. Select the local model at the top. Choose **Run test** to check the reply and graphics memory. JARVIS uses its own chat window and doesn't import your conversations from Ollama.
- **To stop Ollama** — finish active replies, select the arrow near the Windows clock, right-click the Ollama icon and choose the quit option. Other apps using it will need you to open it again.
- **To update** — use the update prompt in Ollama when offered, or get the current Windows installer from the official link above. If a model can't load, update before downloading it again.
- **To remove the app** — close it, then choose **Start → Settings → Apps → Installed apps → Ollama → … → Uninstall**. Model files may be stored separately. Check before removing anything you use in another app.

## Common questions

**Where should I type?** Questions go in the message box. Model names go in the picker. You never have to open PowerShell or paste an install command.

**Is this still private?** A local model can answer on your PC. Ollama's desktop chat has its own history and settings. Keep sensitive information out of a first test. Cloud models and web features may send information off your PC.

**What if my GPU is idle?** Open **Task Manager → Performance** and select the card by name. Try a longer reply and watch dedicated graphics memory. A reading on a 3D graph alone doesn't tell you whether the model is using the graphics card. Check Windows and GPU driver updates if needed.

[Ollama desktop app](https://ollama.com/blog/new-app) · [Windows requirements and removal](https://docs.ollama.com/windows) · [Model sizes](https://ollama.com/library/qwen3.5/tags) · [GPU support](https://docs.ollama.com/gpu)
