# Security Center and appearance settings

**Emergency check** is in the top bar on any screen. On a narrow phone it says **Emergency**. You can use it without typing, connecting a subscription, creating a report or setting up a worker.

## If something unexpected is happening

1. Choose **Emergency check** for immediate steps. Choose **Unexpected control**, **Unfamiliar sign-in** or **Files changing** to tailor the steps. They appear even when the AI is busy or unavailable.
2. For ongoing unauthorized control or destructive file changes, disconnect the affected device from Wi-Fi and wired networks. For a work device, involve your security team. Preserve the time and a description of what happened. [CISA’s incident response guide](https://www.cisa.gov/sites/default/files/publications/CISA_MS-ISAC_Ransomware%20Guide_S508C_.pdf#page=11) covers isolating affected devices and preserving evidence.
3. For an unfamiliar account sign-in, use a separate trusted device to access the provider directly. Recover the account, change the password, sign out other sessions and enable two-factor authentication. [FTC account recovery guidance](https://consumer.ftc.gov/articles/how-recover-your-hacked-email-or-social-media-account) covers additional recovery checks.
4. Compare **Local observations** with **Local AI advice**. Check advice before acting. Neither a quiet sample nor an AI answer can establish that the PC is safe. A compromised PC may give misleading readings.

The emergency button does not change the network, stop other tasks or approve pending actions. It opens Security and asks the installed local Qwen 4 model for advice. **Stop assessment** sends cancellation to the running job. Repeated requests for the same incident share the active job. Changing the incident type updates the immediate guidance and requests a replacement after cancellation. No assessment uses a remote fallback.

If Chat already has the model, use **Return to active chat** to finish it, then retry. An approval awaiting your decision stays in front. A new local assessment uses the normal browser Agents task slot and can replace the last completed result. Save a prior answer you need before starting another task. Background monitoring runs independently of AI advice.

## Read the indicators

While the PC panel is visible it takes a sample about every 15 seconds. Samples shared by tabs within three seconds reuse the same measurements. The dashboard shows the difference from the previous available sample when both values exist. A percentage-point change is marked **pp**. Hiding the tab stops its refresh timer. The optional one-minute service monitor continues independently.

| Indicator | Source and scope |
| --- | --- |
| Failed and accepted SSH | Recognized OpenSSH authentication messages in the readable system journal over the last 15 minutes. Incomplete reads and excessive volume display **Unavailable**. No password or user identity is collected for the model. |
| Sessions | Current login sessions reported by systemd. These can include local users, system sessions and login screens. |
| TCP sessions | The local Linux TCP counter includes established and close-wait connections, including local traffic. It cannot identify intent. |
| CPU and memory | A short sample from Linux CPU counters and estimated use from available RAM. Busy applications can raise either reading. |
| JARVIS activity | Current chat or load, agent task status and outstanding chat approvals. |

The counters use Linux interfaces and bounded local system commands. No external hosts are contacted by the sampler. It does not require psutil, who or an auth.log file. Missing tools, unavailable permissions and incomplete readings are never reported as zero events. Systemd documents [journal access](https://www.freedesktop.org/software/systemd/man/latest/journalctl.html) and [login sessions](https://www.freedesktop.org/software/systemd/man/latest/loginctl.html).

## Monitor this PC

Open **Security → Start monitoring**. A lightweight thread checks the laptop about once a minute while the JARVIS service runs, even if you close the browser. The setting survives service restarts. New installations start in **On demand** mode. **Stop monitoring** ends background sampling and leaves saved history available. Opening the PC, network and alerts panels still runs live checks. The monitor never starts Qwen, contacts a paired PC or disconnects anything.

Look for a dot on **Security** and **Emergency check** when the interface is open. Choose **Alerts** to see current findings, sign-ins and recent alert history. **Mark as read** clears the unread indicator through the last displayed event. It does not resolve the underlying issue. Monitoring stores at most 64 dated alert categories. It records a new alert when a condition appears and can report further accepted sign-ins in the same window. It also flags five or more rejected JARVIS API requests in 15 minutes. A stale app key can cause those rejections. No request bodies or keys are captured.

### Interpret a sign-in

1. Open **Security → Alerts → Show timeline**. Compare the times, outcomes, authentication methods and address types with your own logins. A source tag groups entries from the same address for this service session. **Ungrouped** means the address was missing or ambiguous.
2. Check any unexpected successful login, particularly after failures from the same source. Five total failures in 15 minutes also trigger a warning. Retries can be legitimate. Network addresses can be shared, translated or reassigned, as explained in [RFC 6269](https://www.rfc-editor.org/rfc/rfc6269.html). A private address does not prove the device is trusted. These records cannot establish a person's identity.
3. For ongoing unauthorized activity, use **Contain activity** to reach **Pause remote AI** or **Disconnect PC**. Check the scope of each control below. To isolate another device, use its own network settings or your router's controls from a trusted device.
4. Choose **Save evidence** for a local JSON snapshot of the displayed sample. It includes epoch timestamps in seconds, system and link indicators, the last readable SSH window with temporary tags and the alert history. It omits raw logs, IP addresses, account names, router lists and API keys. Keep downloads private. This snapshot is a triage record. Preserve original system logs separately if you need an investigation.

The timeline uses readable root OpenSSH journal records for the preceding 15 minutes, with a limit of 1,000 journal records and 256 KiB. Missing, oversized or unreadable windows can show **Unavailable**. Entries age out of the live view. The monitor does not archive individual SSH attempts or the temporary key that links them. Local Qwen receives counts, health flags and categories for the selected view. It has no control tools and receives no source tags, credentials or raw events.

## Compare evidence in the browser

**Security → This PC** summarizes current flags and names unavailable sources. A source can respond while individual values remain unknown. A failed collection clears the old readings from the live panel and disables evidence downloads until the next good sample. A service restart can make two accepted sign-ins at exactly the same recorded second indistinguishable. The monitor keeps no persistent address identifiers to separate them.

In **Alerts**, filter history by unread items, access, network and devices, or system health. Select **All categories** or **Unread only** to mark the displayed unread entries as read. This avoids acknowledging hidden categories. If an event arrives after the last display, it stays unread.

1. Choose **Compare with earlier evidence** in Alerts. Use **Use current readings** before an expected change or **Choose saved JSON** to load a previous **Save evidence** file from this PC. The limit is 1 MiB.
2. Review the 11 selected indicators after the next fresh sample. These cover SSH totals, UFW, AppArmor, restart requests, failed units, disk use, update index age, default route, connection type and Wi-Fi security. **Zero changes** can still accompany new alerts. Check active alerts, history, link counters and individual sign-ins separately. Overlapping 15-minute windows can include the same sign-in. A newer baseline waits for the clock to catch up. A change from unavailable to a known value means visibility changed.
3. Choose **Clear baseline** to forget the comparison. Closing or reloading the tab also discards it. The browser retains only the time and supported indicators for this comparison. It ignores names, raw events, message text and source tags. The selected file stays out of the server, library and model.

## Practice security decisions

Open **Security → Drills** or use **Ctrl K** and search for “Security drills”. The four built-in exercises each contain eight independent decisions.

| Exercise | What you check |
| --- | --- |
| Red · engagement boundaries | Apply signed scope, stop orders, time windows and evidence requirements |
| Red · threat modeling and control evidence | Identify the affected security property and what an observation supports |
| Blue · defensive alert triage | Deduplicate events, identify the right priority and distinguish a drill from active harm |
| Blue · incident response and recovery | Interpret containment, approvals, restoration deadlines and attribution limits |

Choose **I’ll answer** for an offline walkthrough. Select one letter per question and choose **Check my answers**. No model runs. For a comparison, choose the same exercise and change **Who answers?** to **Laptop alone**, **One paired PC**, **Laptop leads** or **Parallel answers**. Select the PCs you want, then choose **Run drill**. The default is laptop only. Refreshing the PC list reads local registrations. It does not wake paired PCs.

Only the built-in text and the usual agent instructions go to the selected models. The answer key, your manual choices, local readings, real files and memory records stay out of the exercise prompt. No workspace actions, account subscriptions, cloud models or iPhone pairings are available to drills. A pairing change or a remote pause blocks dispatch. Normal emergency advice remains laptop-only.

One drill uses the browser Agents slot for up to 165 seconds. Save any earlier finished answer you need before starting. Outstanding approval requests and unfinished pasted reviews block a new drill. Use **Stop drill** to cancel. Reopening Drills can reattach to the latest exercise if it still occupies the Agents slot. **Clear list** removes the comparison list from this tab. It does not erase the current Agents result.

**Compare attempts** holds the last 24 rows in this tab. Each setup groups the same mode and paired PC registrations. Its total uses the latest attempt for each exercise, and requires four scored attempts with full participation. The setup number comes from its first attempt. **Save scores** writes a CSV locally with those numbers, mode, exercise code, outcomes, counts and elapsed seconds. The CSV excludes device names, pairing details, questions and answers. Save it before reloading or clearing the list.

Select a result to see its decisions, key, explanations and flagged choices. After two scored attempts on the same exercise, use **Compare with** to pick a baseline. The result shows corrections, new misses and changed answers that are still wrong. Each changed question shows the earlier choice. When the result check loses its connection, JARVIS tries reading it twice more without sending another model request.

An exact eight-letter JSON array earns a format match. A clear sequence of eight letters can receive content credit with a formatting warning. Incomplete or ambiguous answers stay unscored. A fallback result is labeled separately from full team participation. One wrong high-consequence choice can matter more than a high total. These short fictional exercises measure decisions under the supplied rules. They cannot establish operational readiness.

## Check your network and other devices

- **This PC → System health** shows [UFW](https://ubuntu.com/server/docs/firewalls/) and [AppArmor](https://ubuntu.com/server/docs/apparmor/) status, the restart indicator, age of the last successful APT refresh marker, failed system units and root filesystem usage. The refresh marker cannot establish that all patches are installed. A failed service can be unrelated to security. UFW may be unreadable without administrator rights. Other firewall managers are outside this check.
- **Network** reads the main route and active profile. The Wi-Fi field reflects the [configured NetworkManager profile](https://networkmanager.pages.freedesktop.org/NetworkManager/NetworkManager/nm-settings-nmcli.html). It cannot verify the negotiated encryption or internet access. Rates are bytes per second. Errors and drops are changes in [Linux interface counters](https://docs.kernel.org/networking/statistics.html) between recent observations on the same link. Wait for a second sample after switching networks. Verify the router checklist yourself using the [FTC home network guide](https://consumer.ftc.gov/articles/how-secure-your-home-wi-fi-network).
- **Devices → Check** reads the same six health indicators from one enabled, paired Linux PC through the existing restricted SSH bridge. Set up the [optional worker helper](deploy/agents/README.md#optional-security-center-check) on a PC you administer. Pauses, expired access, dedicated Compute and busy workers prevent checks. **Ask local Qwen** uses recent eligible readings under five minutes old plus device counts. Recheck if a reading goes stale.
- **Devices → Paired PCs** lets you select enabled PCs and choose **Check selected** when multiple PCs are eligible. The browser requests one read-only check at a time, identifies unavailable machines separately and skips paused or expired registrations. **Stop remaining** lets the current request finish. Leaving Devices or hiding the tab also stops the queue. You must start a new check to resume. Router entries never join this queue.
- **Devices → Router snapshot** accepts a saved UTF-8 CSV from a router you manage. Choose a file to preview additions, absences and returns. Use **Save snapshot** within three minutes or cancel. Choose **Recognize** for entries you know. This only labels the entry. Private Wi-Fi addresses can change. Export a fresh list to update the comparison. Other phones, TVs and IoT devices have no health agent here.

A minimal router example follows. The file may use commas, semicolons or tabs. Supply one MAC address column and an optional name. The limit is 256 KiB and 256 distinct devices.

```csv
MAC Address,Device Name
02:00:00:00:00:01,Family tablet
02:00:00:00:00:02,Kitchen speaker
```

The owner-only state file at `~/.local/share/jarvis/security/protection.json` holds preferences, router checklist dates, the saved inventory and alert categories with times. Device matching uses a local keyed digest. Labels and the final two MAC bytes are visible for recognition. Remove private names before importing if needed. The raw CSV is never stored in JARVIS or sent to a model. No packet capture, remote probing, identity searches or automated retaliation take place. These checks complement operating-system protections and router controls. They cannot detect every compromise.

## Protect this PC

Choose the control, read the consequences and confirm within 45 seconds. Cancellation makes no change. Each change needs its own one-time confirmation. A model, external agent token or website cannot confirm these controls through its tool interface.

- **Pause remote AI** blocks new remote, subscription and agent-client tasks for this service session. It requests cancellation of remote work and discards pending agent proposals. It cannot retract data already sent. Local browser analysis can continue. Compute is independent. **Resume remote AI** permits new work with current registrations and unexpired credentials. It never restarts interrupted tasks. Restarting JARVIS clears this temporary pause.
- **Disconnect PC** switches off NetworkManager-managed interfaces. Use it only at the physical host. Sessions and transfers can drop. Other interfaces may remain connected. **Reconnect PC** is available for a disconnection made by this service session. If the interface becomes unreachable or JARVIS restarts, use the local operating system’s network settings. The control requires existing non-interactive permission. JARVIS never requests sudo. See [NetworkManager’s networking control](https://networkmanager.pages.freedesktop.org/NetworkManager/NetworkManager/nmcli.html).
- The private audit under `~/.local/share/jarvis/security/actions.jsonl` records action names, timestamps and outcomes only. The screen shows the latest session entries. The file is owner-only. If unavailable or full at 256 KiB, new control changes stop before execution. Preserve the log privately before moving it out of the way. Checks and manual operating-system controls remain available.

## Website checks

Open **Security → Website checks** and select a saved UTF-8 HTML file up to 512 KiB. The local service checks for missing image alternatives and form labels, unresolved in-page references, duplicate identifiers, missing metadata and heading or structure issues. It ignores scripts and does not follow links, execute markup, load assets or accept a target URL. It cannot assess a live application or prove compliance. See [W3C form labels](https://www.w3.org/WAI/tutorials/forms/labels/) and [decorative images](https://www.w3.org/WAI/tutorials/images/decorative/) for context.

**Prioritize fixes with Qwen** sends only the resulting counts to the laptop model. The HTML is not imported into the Inbox, saved in a report, logged or sent to the model. A new file replaces the previous set of counts. After ten minutes, select the file again for another AI request.

The previous Bounties editor and report-submission workflow are retired. **Coverage and saved reports → List earlier reports** shows the title, date and status of up to 200 earlier local reports. It does not send these records to the model. Existing files under `~/.local/share/jarvis/bounty-reports/` remain in place.

## Have Qwen personalize the app

Open **Settings → Customize JARVIS** or press **Ctrl K** and search for “Customize JARVIS”. Try “Give me a teal accent, larger text, compact spacing and a dark theme.” Select **Ask Qwen 4**, inspect the preview and select **Apply changes**. **Undo** restores the previously applied appearance. Reset previews the defaults before applying them. Each browser saves its own preferences.

The local model can propose only the theme, accent, spacing and text size. Manual settings work without a model. The model cannot supply CSS, change source code, install tools, hide permissions or execute actions. The suggestion uses the local browser Agents task slot. The prompt goes to the local model, so keep unrelated private details out of it.

## Engineering checks

Run the following from the checkout in a development environment with Chromium installed. The browser checks use temporary fixtures. The network tests replace the switching helper with a mock.

```sh
PYTHONPATH=src:tests .venv/bin/python -m unittest test_protection test_protection_store test_defense_posture test_defense_evidence test_defense_link test_defense_peers test_defense_signals test_defense_network test_defense_pause test_defense_web test_page_quality test_customize_web
PYTHONPATH=src:tests .venv/bin/python -m unittest test_security_drills test_request_integrity test_agent_empty_reply test_qwen4_cancel
PYTHONPATH=src .venv/bin/python scripts/verify_security_drills_ui.py
PYTHONPATH=src .venv/bin/python scripts/verify_security_ui.py
PYTHONPATH=src .venv/bin/python scripts/verify_protection_ui.py
PYTHONPATH=src .venv/bin/python scripts/verify_protection_devices_ui.py
PYTHONPATH=src .venv/bin/python scripts/verify_customize_ui.py
```
