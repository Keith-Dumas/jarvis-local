# Start and stop an existing system model service

Most people can use [Add PC](../../ADD_PC.md) or a [paired Compute role](../../COMPUTE.md) instead.
This optional administrator setup is for a CPU server whose fixed model already
runs as `jarvis-optiplex.service` under a separate, unprivileged system user.
The owner sees **Start AI** and **Stop AI**. Independent services keep running.
The normal AI enrollment still controls whether the server can receive tasks.

## Installer checklist

1. Keep the AI unit, its dependencies, executable and configuration outside the
   control account's write access. Check that stopping this unit will not stop
   the server's other roles. Test a manual start and stop as administrator.
2. On the hub use the existing expiring, private-network AI registration. This
   option requires an independently verified SSH host key in the hub user's
   known hosts. Kits containing their own pinned host key do not use this path.
   Create a private `agent-power/<worker-id>/` folder beside the AI registry,
   with both directories mode 0700. Generate a separate Ed25519 control key
   named `control.key` in that folder. Keep the private key on the hub with
   mode 0600. Never reuse the AI key.
3. On the server create a separate locked login named `jarvis-power`. It
   needs a command-capable shell for OpenSSH and no administrative groups. Use
   only the new public key. Limit it to the hub's address and an expiry no
   later than the AI registration's. Install [control.sh](control.sh) as
   `/opt/jarvis-power/control`, owned by root in a root-controlled directory.
   Give the login no ability to edit that file or its SSH authorization.
   A restricted authorized key entry has this shape. Replace each placeholder.

   ```text
   restrict,from="<hub-ip>",expiry-time="<YYYYMMDDHHMMSSZ>",command="/opt/jarvis-power/control" ssh-ed25519 <public-key>
   ```

4. Use `visudo` on the server to validate and install only the following two
   operations. Keep the file root-owned with mode 0440. Never permit other
   services, wildcards, shell commands or general systemctl access.

   ```text
   jarvis-power ALL=(root) NOPASSWD: /usr/bin/systemctl start jarvis-optiplex.service, /usr/bin/systemctl stop jarvis-optiplex.service
   ```

5. On the hub, after verifying both registrations, store the value from
   `jarvis.agent_power.binding(registry.root, item)` as ASCII in a private
   `binding` file beside the key. Here `item` is the verified registration
   returned by the AI registry. The binding covers the registration, expiry and
   both private keys. This is an administrator integration, outside the Add PC kit.
   Check **My PCs**. Starting must pass a fresh health check before dispatch.
   An unconfirmed stop leaves dispatch paused and offers **Retry stop**.

When retiring this connection, confirm the service is stopped, revoke its
control key on the server and remove its specific sudoers rule before retiring
the hub binding. Removing a hub key by itself cannot stop a remote process.

See [OpenSSH authorized key options](https://man.openbsd.org/sshd.8#AUTHORIZED_KEYS_FILE_FORMAT)
for the forced command and source, time and forwarding restrictions.
