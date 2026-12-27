# Add a Linux PC for Compute

**Quick start with a new 3.3 kit**

In a private folder on the helper, run `python3 -I jarvis-helper.zip` on the original trusted ZIP. It creates a new folder and starts this installer. Follow the identity checks below. Keep the new folder for removal. The extraction instructions below are an alternative for manual setup. Use only one method.

This kit shares hardware readings and a 15-second **compression speed test**. No AI model is required. This kit does not process personal files, enable mining, grant a shell, run arbitrary software or combine the RAM of two computers. Use the separate AI kit for an inference worker.

## Before you start

- Use two Linux PCs on a trusted private network. The helper needs a regular account, OpenSSH Server on port 22 with an ED25519 host key, Python 3.11 or later at `/usr/bin/python3`, and systemd user services. Use a separate account for each role. Existing AI and document worker logins cannot be reused for this kit. Keep your firewall and SSH server settings unchanged. No public port or router changes are needed.
- To run a benchmark, the PC needs at least four logical CPUs and a readable CPU temperature. An unavailable sensor can still allow hardware monitoring.
- Prepare a separate kit per PC. Transfer it privately, for example on your own USB drive. Only run a kit you created and kept under your control.

## Pair the PC

1. On your JARVIS computer, choose **Add PC → Test a PC**. Give the new PC a short name. Pick 1–30 days. Keep the displayed laptop key fingerprint for comparison. Start and finish pairing within 24 hours, before the deadline JARVIS shows.
2. Copy the ZIP to the new PC. Extract it to a fresh, private folder inside your home directory. Open a terminal there and run the following command without sudo.

   ```sh
   python3 -I quick_pc.py
   ```

3. If several addresses appear, choose this PC’s LAN address. Check that the displayed **Laptop key** matches JARVIS exactly. Only then type **ALLOW**. The installer backs up your authorized keys and adds one restricted entry with an expiry. No test starts.
4. Bring the newly created **jarvis-pair.json** file back to JARVIS. Treat it as private. It contains the account, LAN address, public host key and a temporary Compute permission. Keep it out of public uploads and messages.
5. Open that file in **Add PC**. Check the account and address. Compare the **Helper host key** printed on the new PC with the preview, then confirm. JARVIS contacts only that address and checks hardware readings using a dedicated SSH key. Neither computer’s normal SSH logins change.
6. Once verified, delete the copies of **jarvis-pair.json**. Keep the rest of the kit on the new PC for removal. In **Compute**, choose **Compression**, use two threads and queue a test when the PC is idle. The result is an offline speed measurement.

## Pause, remove or retry

**Pause** blocks new Compute work from JARVIS. To remove the pairing, stop any active test and wait for the worker to finish. Pause the PC. On the helper, open the original kit folder and run the following command.

```sh
python3 -I quick_pc.py --remove
```

Type **REMOVE**. This revokes the exact matching key, removes the permission and archives the worker folder. Other SSH keys remain in place. Use **Forget** in JARVIS to remove the corresponding laptop registration and key. Forgetting alone cannot revoke a copy of the permission on another PC.

If the key, PC address or name is unexpected, stop before confirming. If a check times out, confirm the address, SSH service, account and clocks, then preview the same file again. Moving the helper to a new address may require a new pairing. A failed verification leaves the PC out of the active registry. If the kit expired or pairing was abandoned after installation, remove it on the helper before creating a fresh kit.

A PC already using a manually configured Compute worker must keep using its original management procedure. This kit refuses to replace an existing worker or add a second Compute registration for the same address.
