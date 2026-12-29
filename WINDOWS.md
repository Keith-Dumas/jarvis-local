# Chat with a local AI on Windows 11

**JARVIS Windows Chat** is a preview for one person on a 64-bit Intel or AMD PC.
Ask questions, switch between local models, see how fast they answer and free memory when you finish.
The full [Ubuntu app](DESKTOP_INSTALL.md) also has Inbox, saved conversations, software projects and PC workers.

**You need** a recent Edge, Chrome or Firefox browser, internet for setup and about **10 GB of free space** for the downloads, Ollama and the starter model. A graphics card is optional.
You can use the preview without a subscription, API key, Linux, Python or a terminal.

## 1. Open JARVIS

**This preview is in testing.** If you have access to the Windows Chat test release, open [GitHub Releases](https://github.com/Keith-Dumas/jarvis-local/releases) while signed in and select **JARVIS-Windows-Chat-x64.zip** under **Assets**. If you only see Ubuntu, the Windows ZIP isn't available to your account yet.

**Want to try local AI today without the ZIP?** Start with [Ollama for Windows](https://ollama.com/download/OllamaSetup.exe). Install it as described in step 2 and open the Ollama app. In its chat window, use the model picker to select a small local model such as **qwen3.5:2b**, allow the download and ask “What is 12 plus 7?” Choose a local model for use on your PC. The JARVIS controls in the screenshots below require the preview.

1. Open **File Explorer → Downloads**. Find **JARVIS-Windows-Chat-x64.zip**.
2. Right-click it, choose **Extract All… → Extract**, then open the **JARVIS Windows Chat** folder.
3. Double-click **JARVIS Chat.exe**. If Windows hides extensions, look for **JARVIS Chat** with type **Application**. The app opens a private tab in your usual browser. Keep its address to yourself.

This is an unsigned preview. If Windows blocks it, leave protection enabled and stop. You can still try the official Ollama app below. The **Source code** archives and the green **Code** button are for developers. A file ending in **.deb** is for Ubuntu.

## 2. Install Ollama once

Ollama is the app that runs the AI on your PC. **Already see “Ollama ready” or “Ollama connected”?** Skip to step 3.

1. In JARVIS, select **Download Ollama for Windows**. You can also [download OllamaSetup.exe directly from Ollama](https://ollama.com/download/OllamaSetup.exe). If you land on the [Ollama website](https://ollama.com/download/windows), choose **Windows → Download manually**. You can ignore the box of code.
2. When the download finishes, open **Downloads → OllamaSetup.exe**. Choose **Install** and finish the setup window.
3. Open **Start**, search for **Ollama** and select the app. Leave it running. If it opens its own chat window, switch back to the JARVIS tab.
4. In JARVIS select **Check again**. You should see the model setup screen or your installed models.

![The Connect Ollama screen with the installer and Check again buttons](docs/windows-get-ollama.png)

## 3. Get a model

A model is the AI that writes your replies. **Qwen 3.5 2B** is a small first download. You can choose a different compatible local chat model later.

1. Select **Get Qwen 3.5 2B → Download**. If you see a model list instead, pick an installed local model or select **Get Qwen**.
2. Wait for the download to finish. It needs roughly 3 GB. Progress can restart when the next file begins. Choose **Stop** to cancel.
3. When **qwen3.5:2b** appears in the list, you're ready. You can disconnect from the internet and keep chatting.

![The model setup screen with Get Qwen 3.5 2B and Check installed models](docs/windows-get-model.png)

## 4. Ask a question

Click **Message JARVIS**, type **What is 12 plus 7? Answer with just the number.** and choose **Send**. The model loads automatically. Expect **19**. The first reply can take longer while the model loads. **Stop** interrupts a long answer.

![Example of a local reply with model, memory and chat controls](docs/windows-chat.png)

*The screenshots use example responses and simulated memory readings. Your computer will show its own results.*

## 5. Check the graphics card

Click **Run test**. JARVIS asks for the capital of France. **Test matched Paris** means the expected reply came back. A longer sentence can fail this exact check even if it's correct. The short answer is a connection check. To compare speed, send the same longer question twice and compare the second runs on each model.

| What JARVIS shows | What it means |
| --- | --- |
| Ready to load | Send a message or choose **Load**. |
| Using GPU memory | Ollama put some or all of the model in graphics memory. You can check card activity separately in Task Manager. |
| CPU only | The model is in system memory. You can still chat. |
| GPU allocation unknown | JARVIS couldn't confirm placement. Choose **Refresh models** and retry. |
| tokens/s | How quickly the model generated pieces of text. This excludes some waiting time. |

To check **which** card, right-click **Start → Task Manager**, choose **Performance** and find your GPU by name. If you see Intel and NVIDIA, check the NVIDIA panel. Compare **Dedicated GPU memory** before loading and during a longer reply. Other programs can use the same memory.

**Save report** downloads a small file called **JARVIS-model-test.json**. It contains the test outcome, timing, token counts and memory numbers. It leaves out your chats, computer name, model name and launch address. Saving it is optional. JARVIS doesn't upload it.

## Next time

- Open **Ollama** from Start if needed, then double-click **JARVIS Chat** in the extracted folder. You only download each model once.
- Choose **New chat** for a clean conversation. Select a recent conversation to go back. **Delete chat** removes it from this tab. Only recent turns are sent to the model.
- Select another model at the top and send a message. To free memory first, choose **Unload** on the old one. Unloading keeps the download on disk.
- Copy anything you want to keep before **Quit → Quit**. Reloading or closing this tab also clears the conversations. **Refresh models** updates the list without losing chats.
- Ollama runs separately. To stop both apps, choose **Unload**, quit JARVIS, then right-click Ollama near the Windows clock and choose **Quit Ollama** if shown.

## If you're stuck

| I see… | Try this |
| --- | --- |
| Files full of code | Return to the Windows Chat release. Look for the ZIP named in step 1 under **Assets**. |
| Connect Ollama again | Open **Start → Ollama**, wait for it to start and choose **Check again**. Use the standard local installation. You never need to open a router port. |
| My model is missing | Choose **Check installed models** or **Refresh models**. The preview accepts local chat models. Cloud models and embedding models can't answer here. Try the starter first. |
| The download stopped | Open **File Explorer → This PC**, check free space, reconnect and choose **Get Qwen** again. |
| A blank or disconnected tab after sleep | Reopen **JARVIS Chat.exe** from the extracted folder. Old bookmarks won't start the app. |
| A slow reply or CPU only | Close heavy apps, check **Windows Update** and your GPU manufacturer's driver app, then reopen Ollama and retry with the starter. |
| An answer stops early | Choose **New chat**. Ask one shorter question at a time. This preview accepts 4,000 characters per message and uses a limited part of the conversation. |

**Privacy.** Setup contacts GitHub and Ollama to download software and model files. This preview sends chat requests to Ollama on this PC. It keeps conversations in tab memory and has no cloud fallback or web search. Browser history, downloads and Ollama's own settings and logs are separate. Use fictional prompts for bug reports. Keep launch links and private screenshots out of public issues.

[Official Ollama for Windows guide](https://docs.ollama.com/windows) · [Qwen model information](https://ollama.com/library/qwen3.5:2b) · [How Ollama reports GPU memory](https://docs.ollama.com/api/ps)
