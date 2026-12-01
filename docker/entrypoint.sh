#!/bin/sh
# Start Tonearm as PUID:PGID (Unraid: 99:100), after making sure it can write /data.
# Docker creates a missing appdata folder as root, which the app user can't write to.
set -e
DATA="${TONEARM_DATA:-/data}"
if [ "$(id -u)" = "0" ]; then
    PUID="${PUID:-99}"; PGID="${PGID:-100}"
    mkdir -p "$DATA"
    # only what Tonearm owns; never touches the music
    chown "$PUID:$PGID" "$DATA"
    find "$DATA" -xdev \( ! -user "$PUID" -o ! -group "$PGID" \) -exec chown "$PUID:$PGID" {} + 2>/dev/null || true
    export HOME="$DATA"
    exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi
if ! [ -w "$DATA" ]; then
    echo "Tonearm can't write to $DATA (running as user $(id -u):$(id -g))." >&2
    echo "Fix: remove 'user:' from the compose file (the image picks the user itself, PUID/PGID)," >&2
    echo "  or on the host: chown -R $(id -u):$(id -g) <your appdata folder>" >&2
    exit 1
fi
exec "$@"
