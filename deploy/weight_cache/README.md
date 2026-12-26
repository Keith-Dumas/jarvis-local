# Reclaimable model cache

Two optional user timers help the tested Qwen 4 installations read their sparse token embedding table. The laptop and Worker1 use separate profiles. This does not pool memory across machines or change the context window.

The helper only reads the known second weight shard when the matching offline model process is present. The first shard was already nearly fully cached on both machines. The worker never opens a chat, a model API, the Inbox or the database. The timer checks every four minutes. After a successful pass a small runtime marker for the file version prevents another read during the same login. Weight changes invalidate the marker. An interrupted pass can retry.

| Profile | Maximum pass | Allowance beyond first weight shard |
| --- | ---: | ---: |
| laptop | 10,944 MiB | Keep 8,192 MiB available |
| worker1 | 2,048 MiB | Keep 3,584 MiB available |

The allowance is a conservative calculation using Linux MemAvailable and the size of shard one. Other programs can still use these pages. The kernel can reclaim the cache at any time. No memory is locked. The helper checks for swap, pressure, process exit and headroom before and during the pass. It uses idle I/O priority and runs independently of model loading. It creates no copy of the model on disk. The initial pass costs SSD reads and takes several seconds, so short or infrequent use may see little benefit.

## Operation

The installed script is under `~/.local/share/jarvis-weight-cache/warm.py`. Its paired user unit templates live in `~/.config/systemd/user`. The profiles are specific to the file paths, GGUF layout and hardware tested here.

Use the following commands on the corresponding machine. Set `profile=worker1` instead on the secondary computer.

```sh
profile=laptop
systemctl --user status jarvis-weight-cache@${profile}.timer
journalctl --user -u jarvis-weight-cache@${profile}.service -n 5
systemctl --user disable --now jarvis-weight-cache@${profile}.timer
systemctl --user stop jarvis-weight-cache@${profile}.service
```

Enable again with `systemctl --user enable --now jarvis-weight-cache@${profile}.timer`. Disabling leaves existing pages under normal Linux management. There is no need to clear system caches.


### Optional timer template

Save this as `jarvis-weight-cache@.timer` alongside the service.

```ini
[Unit]
Description=Check for a newly loaded local model

[Timer]
OnActiveSec=30s
OnUnitInactiveSec=4min
AccuracySec=15s

[Install]
WantedBy=timers.target
```
