#!/bin/sh
# Startet als root nur, um die Rechte des Datenverzeichnisses anzupassen
# (z. B. ein bestehendes ./data-Volume aus einer frueheren Version, das root gehoert),
# und fuehrt die Anwendung danach ohne Root-Rechte aus.
set -e

if [ "$(id -u)" = "0" ]; then
    mkdir -p "${DATA_DIR:-/app/data}"
    chown -R gateway:gateway "${DATA_DIR:-/app/data}"
    exec setpriv --reuid=gateway --regid=gateway --init-groups "$@"
fi

exec "$@"
