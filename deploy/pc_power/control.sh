#!/bin/sh
# Install under a root-owned, non-writable path. A separate restricted
# SSH key can operate only the preinstalled CPU model service.
set -eu
export PATH=/usr/bin:/bin
case "${SSH_ORIGINAL_COMMAND:-}" in
  start)
    /usr/bin/sudo -n /usr/bin/systemctl start jarvis-optiplex.service
    /usr/bin/systemctl is-active --quiet jarvis-optiplex.service
    printf 'started\n'
    ;;
  stop)
    /usr/bin/sudo -n /usr/bin/systemctl stop jarvis-optiplex.service
    [ "$(/usr/bin/systemctl show -p ActiveState --value jarvis-optiplex.service)" = inactive ]
    printf 'stopped\n'
    ;;
  state)
    /usr/bin/systemctl show -p ActiveState --value jarvis-optiplex.service
    ;;
  *) exit 64 ;;
esac
