#!/bin/sh
# Hosts often attach the data disk as root. Hand it to the app's own user, then
# run the app without root's powers.
set -e
if [ "$(id -u)" = 0 ]; then
    chown -R app:app "$DATA_DIR"
    exec setpriv --reuid=app --regid=app --init-groups "$@"
fi
exec "$@"
