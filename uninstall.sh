#!/bin/sh
# Removes the service and the program. The history is kept unless --purge is given.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "Error: run it with sudo" >&2; exit 1; }
systemctl disable --now pipower5-monitor 2>/dev/null || true
rm -f /etc/systemd/system/pipower5-monitor.service
rm -rf /opt/pipower5-monitor
systemctl daemon-reload
if [ "${1:-}" = "--purge" ]; then
    rm -rf /var/lib/private/pipower5-monitor /var/lib/pipower5-monitor /etc/default/pipower5-monitor
    echo "Removed, history included."
else
    echo "Removed. Still there: the history in /var/lib/private/pipower5-monitor, and the settings with the"
    echo "alert address in /etc/default/pipower5-monitor. To delete them too, use --purge."
fi
