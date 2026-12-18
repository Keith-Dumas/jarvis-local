# Use an iPhone as a temporary JARVIS agent

Use the model already working on the phone. It can check a snippet, answer a
short question, or review an explicitly shared draft. It runs separately from
the laptop. No purchases, cloud account or desktop SSH credentials are needed
for an existing OnDevice setup.

## Choose the model on the phone

Start [JARVIS Local](GETTING_STARTED.md) on Linux. On iOS you must manually
open the app, load the model and start its local API server. Keep OnDevice
in the foreground on an unlocked phone while using it. Connecting a cable
or joining the network does not start the server or grant access.

Choose a **text chat model already downloaded in OnDevice** that can answer
a short question locally. JARVIS uses the app's OpenAI-compatible model list
and chat endpoint. You can use a different model from your computer's.
JARVIS does not install weights on the phone or switch models for you.

In **JARVIS → Settings → iPhone → Help with model loading**, the first test
uses the app's default acceleration and, when available, a 2,048-token
context with thinking turned off. Ask “What is 2 + 2?” on the phone. If
loading fails, close other models or try a smaller compatible model you have.
Continue once the selected model can reply locally.

## Connect with OnDevice

1. **On the phone**, leave the test chat in OnDevice, then open
   **Studio home → Local API Server → Start**. Keep HTTPS enabled. If prompted,
   allow Local Network. Check that the model is still loaded and leave the
   app in front on the unlocked phone.
2. **On the laptop**, open **JARVIS → Home → Connect iPhone**. You can also
   use **Settings → iPhone**. Leave **OnDevice** and **Private network** selected.
   Both devices must be on the same trusted network. Ethernet on the laptop works.
3. **On the phone**, under **Connection → OpenAI**, find the current Base URL.
   Enter it in **Phone address** on the laptop. A numeric private IPv4 address
   and port also work. The usual port is 11434. Choose **Check server**.
4. Compare the **entire** `sha256//…` value shown on the laptop with
   **Connection → OpenAI → TLS public-key pin** in OnDevice. Stop if either
   is missing or different. Only after an exact match, check the box.
5. In OnDevice, choose **Authentication → Reveal key**. Enter the phone key
   only in the **Phone API key** field in local JARVIS. Never paste the key
   or a generated command into chat, a terminal, a screenshot or a support ticket.
   Select **Connect**. Under **Test the model → Loaded model**, select the
   exact model you tested on the phone. If it is missing, check OnDevice,
   then reconnect.
6. Select **Try a sample → Run on iPhone**. Check the answer. The elapsed
   time includes model checks, prompt processing and transfer. Any rate here
   is for the whole request. The phone app can report a different decode rate.
7. After a successful sample, optionally select **Authorize for one hour →
   Open agents**. Under **How to work**, choose **One remote agent** and
   select only the phone. Try “Give one test case for a function returning
   the first list element.” Check the recipient before choosing **Run task**.
   **Review a draft** also sends the laptop draft. Only share text intended
   for this device.
8. **Remove phone agent** stops delegation. **Clear and disconnect** also clears
   this tab. Stop the phone server when finished. A sent task can still finish.

[OnDevice server screen](https://github.com/Mesutcydev/ios-local-llm/blob/af1823bac71d007cc0d9fe49cec487fc8c455d5d/IOSLocalLLM/Views/Bridge/LocalAPIServerView.swift#L421-L488)
and [public-key pin implementation](https://github.com/Mesutcydev/ios-local-llm/blob/af1823bac71d007cc0d9fe49cec487fc8c455d5d/IOSLocalLLM/Services/Bridge/BridgeIdentity.swift#L149-L163)
document the controls for this app version. If they differ, check the installed
app before proceeding. Do not switch off encryption to get past a warning.

## Limits and recovery

- The scratchpad keeps its key in this tab. Authorization gives JARVIS an
  in-memory copy for at most one hour including after the tab closes. Authorized
  coding clients may delegate text during this time. Pausing preserves expiry.
  Restarting the JARVIS service ends the grant. The phone has no direct desktop
  access. No transcript, inbox, memory or file is automatically attached.
- The address can change. Changing address or port clears the comparison.
  If the key is rejected or the public key changes, reconnect from step 1.
  No automatic task replay or fallback to another network. Keep the server
  off public networks and never forward the port through a router.
- If you change models, remove the old authorization, reconnect, select the
  new model, run another sample and authorize again. For slow answers
  shorten the task. One request at a time, up to 12,000 input characters,
  512 output tokens and a 90-second generation deadline. Truncated answers
  are excluded from delegated results. Check history settings on the phone.
  The separate **Agents → Time limit** applies to the whole job. Its default
  of 15 minutes does not extend the phone's generation limit or keep iOS awake.
- **USB cable** is optional. Connect only the intended unlocked phone, accept
  the iOS trust prompt, and choose USB instead of Private network. Follow the
  same pin comparison. The Linux usbmuxd service must respond. A link speed
  shown under **Settings → Runtime** does not prove that a model is reachable.
  If the relay fails, explicitly select Private network and pair again.
- The separate legacy PocketPal connector checks for mandatory authentication.
  Its plain HTTP Wi-Fi mode is for manual tests only and exposes text and
  credentials on the network. Use OnDevice with pinned HTTPS for LAN delegation.

## Protocol and verification

Browser-authenticated `POST /api/phone/identity` accepts only transport, address
and port. It performs a TLS handshake with no HTTP request, prompt or bearer.
For OnDevice the UI requires a verified SPKI SHA-256 pin for both transports.
Each new socket checks the certificate dates and the key against that pin
before sending headers. OpenSSL on the laptop is required. No redirects, proxy,
DNS lookups or automatic downgrade. Legacy unpinned OnDevice requests are rejected even over USB.
Only the local desktop session can issue the one-hour grant at `/api/phone/agent`.
The phone receives only model-list and chat-completion requests. No phone token
or device identifier is returned in status.

Run these checks from the project root. They use disposable credentials,
real TLS over loopback, synthetic USB and temporary browser sessions.

```sh
.venv/bin/python -m unittest discover -s tests -p 'test_phone*.py' -q
.venv/bin/python scripts/verify_phone_ui.py
.venv/bin/python scripts/verify_phone_agent_ui.py
```
