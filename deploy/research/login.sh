#!/bin/sh
# Only the forced command can start this one-query worker.
set -eu
exec 2>/dev/null
umask 077
[ "$#" -eq 0 ] && [ -z "${SSH_ORIGINAL_COMMAND:-}" ] && [ -z "${SSH_TTY:-}" ] || exit 1
cd /opt/jarvis-research
exec /usr/bin/env -i PATH=/usr/bin:/bin LC_ALL=C.UTF-8 MALLOC_ARENA_MAX=2 \
    /usr/bin/python3 -ISB /opt/jarvis-research/worker.py
