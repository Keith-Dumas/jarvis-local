# RAM-resident Python manuals

The optional research worker can answer narrow public documentation requests from a local copy of selected [Python 3.14 standard library manuals](https://docs.python.org/3.14/library/). Try **Python 3.14 documentation for pathlib Path.read_text** or **Python docs for json and pathlib**. Results cite the official manual URLs.

A request must explicitly mention Python, a documentation or reference term, and one to three supported modules. The worker uses ordinary search on a miss. Direct links, recent changes, other version requests, unavailable documents and unsupported terms should use fresh web research. **Laptop only** skips the research PC. The index cannot read your Inbox or start builds.

## Setup and refresh

Only the operator's build command contacts the public documentation server. It uses a fixed list of 49 HTML pages. It skips code blocks, ignores redirects, refuses attachments and never follows source links. Each snapshot contains extracted headings and passages, a version, and a build timestamp, with a SHA-256 checksum line preceding the JSON. Keep snapshots out of source control. The checksum detects corruption. File ownership and trusted transfer matter for authenticity.

Build under an unprivileged account in a private staging directory with a new output filename. From this source directory run the following commands.

```sh
umask 077
stage=$(mktemp -d)
python3 -ISB doc_index.py build "$stage/manuals.json"
python3 -ISB doc_index.py check "$stage/manuals.json"
python3 -ISB doc_index.py bench "$stage/manuals.json"
```

Review the benchmark's `missed` list. Its 20 cases look for a symbol and a related word in the selected passages. The timing covers 1,000 in-process searches. SSH, generation and network time require separate measurement.

After verification, install the script and snapshot as root-owned, read-only files on the research PC. Preserve the last working version when replacing files. The service user needs read permission. Run the server in a separate unprivileged service with no IP access. For example, use the following command in the service.

```sh
/usr/bin/python3 -ISB /opt/jarvis-research/doc_index.py serve /opt/jarvis-research/manuals.json
```

Use a private systemd runtime directory named `jarvis-doc-index`, mode 0750, owned by the index user and the research worker's group. Keep `RuntimeDirectoryPreserve=no` so a stopped service leaves no stale socket. Restrict sockets to `AF_UNIX`. The service binds `/run/jarvis-doc-index/index.sock` with mode 0660. The worker's `lookup(query)` returns validated page records or an empty list on failure. The request has a 250 ms deadline. The service builds an in-memory word index once per start. It has no query cache, request log or network listener.

Refresh within 30 days, then restart just the index service. The server checks the snapshot age on every lookup. A stale snapshot, stopped service, invalid response or busy socket sends eligible requests back to the existing research route. Stop the index service to disable this optimization without stopping model inference or the guest website.

## Local checks

From the project root, run `python3 -ISB tests/test_doc_index.py` for offline tests with a synthetic snapshot and a temporary private socket. [Research worker operation](../research/README.md) describes host-side routing.
