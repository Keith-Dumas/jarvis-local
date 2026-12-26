# Edit photos, video and comics inside JARVIS

Use the owner application on the laptop. **Home → Create image** opens the quick image generator. **Video, photo & comic editor** opens the full editor inside the same window. Press **Ctrl K** and search for **timeline** to jump straight to video enhancement. The separate Frame Studio launcher and the existing draft handoff remain available.

## Pick a task

| Goal | What to do |
|---|---|
| Generate one or more stills | Use **Create image**, select the model and number of images, then **Generate image**. The AI writer is optional. |
| Recover an image job | Reopen **Create image**. If you closed the browser tab or refreshed, click **Last image job**. This retrieves the current JARVIS image ticket and does not submit another job. |
| Edit a photo | Open **Edit photo** in Create, select a model and describe the change. Click **Edit here**, then choose your image explicitly. |
| Draw or continue a comic | Open the editor and choose **Comic**. Start a story, select **Continue** with previous panels, or assemble your own images. Review the storyboard before generating. |
| Generate video | Choose **Video** for a new clip. Use a short duration first. |
| Restyle an existing video | Choose **Remix** and select the source. Start with **Short clip**, review the motion, then choose the full movie if satisfied. |
| Clean up existing animation | Choose **Enhance → Animation**. Select a source and try **5-second sample** before a full render. Use **Fast cleanup** for a lighter filter. |

## Check the timing

Choose a local video with the file picker. For a browser-playable file, the preview shows a **Clip start** slider. Drag to a timestamp or pause the player and click **Use playhead**. The corresponding time in seconds updates in the settings. Full-video mode starts at the beginning. On a format the browser cannot preview, enter the start time in the sample settings instead. For a very large file on the laptop, the editor also supports a local path, avoiding a temporary upload copy.

## Leave and return

Wait until the upload finishes and the job starts rendering. **Back to Create** returns to the quick editor. **Close** closes both panels. A started render runs on the laptop after the browser tab closes. Open the editor again to reconnect to its current job, see progress or view the completed output. The embedded editor skips the standalone gallery. It does not automatically open an older private output.

A job handle is temporary. Starting another job or restarting the owning service can replace it. Finished media stays in `~/FrameStudio/Outputs`. Keep original media until you have checked the result. For a paused movie or whole-animation enhancement, reselect the original file with the same settings to reuse saved sections. The explicit **Save setup** option stores the movie prompt and settings in this browser. Unsubmitted drafts and unfinished uploads do not automatically resume.

## How the laptop hands off the GPU

An active chat or render keeps the model reservation until it finishes. A compatible idle model can stay ready. Starting a different kind of work asks the idle runner to release the GPU. If another task is actively computing, finish it or stop it from the window that owns it. Frame Studio will not kill an unrelated process. A remote GPU is used for enhancement only when selected for that run.

The editor requires the normal private desktop addresses and an authenticated owner session with tools enabled. A one-use grant expires after 30 seconds. The request uses the exact parent and child origins and window identities, following the browser guidance for [postMessage](https://developer.mozilla.org/en-US/docs/Web/API/Window/postMessage) and [frame ancestors](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy/frame-ancestors). No owner or Studio service credential goes in the frame URL. The guest Model Chat website has no editor access. For installation or recovery, see [optional setup](OPTIONAL_SETUP.md).
