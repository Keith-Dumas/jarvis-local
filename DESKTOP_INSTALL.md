# Install JARVIS Local on Ubuntu Desktop

Use **Ubuntu Desktop 26.04, 64-bit Intel or AMD**. This package uses Ubuntu’s
Python 3.14, GNOME and systemd. You can try the library without a GPU or AI
model. For a VM, do these steps **inside the Ubuntu desktop**. A “Try Ubuntu”
session loses its files when shut down. Use an installed system to keep them.

## Install and open

1. In Firefox, download [**jarvis-local_3.3.1-6_amd64.deb**](https://github.com/Keith-Dumas/jarvis-local/releases/download/v3.3.1/jarvis-local_3.3.1-6_amd64.deb) from this repository’s release. This is a separate, unsigned installer. The GitHub **Code → Download ZIP**
   contains source files. Opening install.py in Files can start a text editor.
2. Open the completed download with **App Center**. Check the package name
   and version. Ubuntu warns about third-party packages. If you cannot verify
   where the file came from, cancel. Otherwise select **Install**, confirm,
   then authenticate with Ubuntu when prompted.
3. After **Installed** appears, press the Super key and type **JARVIS**.
   Open the blue **JARVIS Local** icon. If it takes a few seconds to appear,
   close search and try again.
4. Leave both options unchecked for a first look. Click **Continue**. If
   Ubuntu says Firefox is ready, select Firefox to see your private JARVIS tab.
   Reopen from the icon whenever you need a new tab. Keep the login link private.

## Check the library

Start with an empty **JarvisInbox** in your home folder. On Home choose
**Try a sample note → Upload to inbox**. Scroll down and select **Scan inbox now**
to check the whole inbox. When you see **1 record**, choose **Search for Fernlight**.
The result should mention the blue footbridge and 9 AM on Saturday.

For automatic scanning, right-click **JARVIS Local** in Applications and choose
**Startup and inbox settings**. Select **Scan JarvisInbox automatically**,
then **Continue**. Finish active work, choose **Stop JARVIS** from the same
menu and reopen the app. Closing a browser tab leaves JARVIS running.

## Download your first model

1. Select **Set up local chat** on Home or in an empty Chat. You can also find it in **Models**. If you already use an installed model, keep it. The model picker still lets you switch between them.
2. Check the name and size. The starter list estimates memory and disk needs for four Qwen3.5 sizes. Try **0.8B** for the smallest download or **2B** for an 8 GB machine. A bigger model can take considerably longer to answer.
3. Choose **Download**. The [Ollama registry](https://ollama.com/library/qwen3.5) receives the model request. Downloads need internet access. The app never sends your documents or chats with that request. The progress bar measures the current file, so it can start again for the next file. You can close the dialog, return to setup or stop and retry.
4. Choose **Start chatting**. Try “What is 12 plus 7? Give just the number.” If the answer is slow, check **Models** for an installed smaller option. A local CPU model can take time to read the first prompt.

The desktop package uses the existing local Ollama service when available. Otherwise it starts its CPU engine on this computer's loopback interface after you ask for a model. The bundled engine disables Ollama cloud features. It starts again with JARVIS and stops when JARVIS stops. A separate Ollama installation manages its own settings and lifecycle. The source checkout needs its own engine. Starter downloads are disabled for custom endpoints.

**Want to stay offline after downloading?** In Chat, switch **Auto web** off.
When enabled, public questions may go to a search provider on Send. Check
the preview above the composer. The starter model itself runs on this PC.
An offline reply can take time on a small CPU.

## Make a first project

Choose **Home → Build software**. Type a task and choose **Build here**. The **Run task** button can be unavailable when the native laptop model is missing. **Build here** can use the downloaded starter. Try “Write sum.py to add all integers from 1 to 10. Print only the computed sum. Verify it prints 55.” Check the proposed file and command before approving each. Open **My builds** to find the file again. A successful syntax check alone does not establish that the program works. For a new Python script with an exact expected output, JARVIS proposes the offline check after saving. If the actual output differs, review any proposed correction and the repeat test. A small model might fail to provide a valid repair. Small models can fail. Keep the error and try a more capable local model when needed.

## What needs more setup

- To add a helper, see [Add a PC](ADD_PC.md). The other PC needs a working
  SSH server and a private network. The installer leaves SSH settings alone.
  An AI helper also needs a non-admin account, a supported runtime and model.
  On the helper, right-click **JARVIS Local → Pair this PC**, choose the
  original ZIP from your own main PC and verify the keys. Return only
  **jarvis-pair.json** from the new **JARVIS-helper-…** folder in Home.
  Keep the ZIP for **Remove this helper**.
- This core package omits optional desktop capture, guest clipboard and
  separate server or image-generation installations. For those workflows
  and spare CPU or GPU jobs use the [source setup](GETTING_STARTED.md).
  If you already have a jarvis.service installation, keep using that launcher.
  The desktop app will not replace that service.

## Update a desktop installation

1. Finish any running jobs, choose **Stop JARVIS** and back up your data.
   Download the new .deb from the release and verify it before installing.
2. Open it in App Center. If **Installed** appears before you have installed
   the update, the old version may still be on your PC. Keep it installed.
3. For an in-place update, right-click the new .deb in Files. Select
   **Open With → Software Install**, check the version, choose **Install**
   and authenticate with Ubuntu. Then choose **Open**.
4. Search for a note you saved before the update. You should see it without
   uploading it again.

If **Software Install** is missing, connect to the internet, search App
Center for **gnome-software**, choose the **Debian packages** filter and
install **Software** from Ubuntu. Reopen App Center if the search fails.
Then return to step 3.

We checked this in Ubuntu Desktop 26.04.1. App Center showed **Installed**
while revision 4 was still installed. Software Install upgraded it to
revision 6. The sample note kept its original record ID and appeared once
in search.

Before uninstalling, remove any helper grants, uncheck **Start at sign-in**
and stop JARVIS. Removing the package leaves personal files in your home
folder, including **JarvisInbox**, **JarvisWorkspace**, **.local/share/jarvis**
and **.config/jarvis-local**. Model files downloaded by the bundled engine remain in **~/.ollama/models**. Other Ollama tools can share those files.
