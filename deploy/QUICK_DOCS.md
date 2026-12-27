# Add a Linux PC for document checks

**Quick start with a new 3.3 kit**

In a private folder on the helper, run `python3 -I jarvis-docs-helper.zip` on the original trusted ZIP. It creates a new folder and starts this installer. Follow the identity checks below. Keep the new folder for removal. The extraction instructions below are an alternative for manual setup. Use only one method.

Choose this if you want another PC to count repeated lines, check JSONL examples and estimate compressed size. A GPU, model and additional background service are unnecessary. The checker can work independently of your AI or Compute workers. Network transfer can make a small file faster to check on the laptop.

## Pairing

1. Choose **Add PC → Check documents**. Keep the laptop fingerprint visible. Give each helper a separate kit. The ZIP includes a public key, a one-time pairing invitation, the laptop’s local address and the checker software. Transfer it privately. Never post it online.
2. Use a trusted Linux computer on the same private network with OpenSSH Server on port 22, an ED25519 host key and Python 3.11+ at /usr/bin/python3. Use a non-administrator account separate from your AI and Compute login. Extract the ZIP into a new private folder inside that account’s home directory.
3. In that folder, run the following command.

   ```sh
   python3 -I quick_docs.py
   ```

4. If prompted, choose this PC’s private address. Check the laptop address and fingerprint shown here against JARVIS. Type **ALLOW** to back up authorized keys and add the temporary, restricted key. No SSH settings, passwords or firewall rules change.
5. Copy only **jarvis-pair.json** back to JARVIS. This private file includes a temporary permission. In **Add PC**, open the file and check the account, helper address and host key against the helper terminal. Confirming sends a short fictional document to the checker. No personal file is sent during setup.
6. Once JARVIS confirms the report, delete the pairing file on both PCs. Keep the rest of the original kit for removal. Finish pairing within the displayed deadline. The permission ends at the UTC time shown on the helper.

## Using it

In **Compute → Document checks**, select the paired PC and a workspace text file. Preview locally and review the destination, file size and fingerprint. The approved operation sends the **entire selected file** to the checker. The checker processes it in memory and returns a report. Administrators on the receiving PC could inspect its memory, so use only trusted PCs. JARVIS records a local job summary. System software may log connection events.

Try a disposable file containing two identical lines and one different line. The expected result is one repeated line. Supported inputs are UTF-8 TXT, Markdown, CSV and JSONL up to 16 MiB with at most 100,000 lines and 256 KiB per line. A changed file requires another preview. Checks do not add records to your library or training data.

## Removal and recovery

Stop any active document check. Pause the helper in JARVIS. To revoke its key run the following command from the original kit folder on the helper.

```sh
python3 -I quick_docs.py --remove
```

Type **REMOVE**, then use **Forget** on the laptop. Forgetting removes the local registration and key. The helper command handles the matching authorization on that PC.

If pairing fails, confirm the clocks, SSH service, LAN addresses, permission deadline and the worker account. Compute and remote access must be allowed and JARVIS must allow approved actions. A changed laptop address can invalidate access. To start over, revoke the old kit on the helper and create another one with a new name. Keep manually installed workers under their existing management procedure.
