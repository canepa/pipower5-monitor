#!/bin/sh
# Installs or updates PiPower 5 Monitor as a systemd service.
set -eu
cd "$(dirname "$0")"

fail() { echo "Error: $*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || fail "run it with sudo"
/usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || fail "Python 3.9 or later is needed"

# The value of a setting, without the optional quotes.
setting() { sed -n "s/^$1=//p" /etc/default/pipower5-monitor 2>/dev/null | tail -n 1 | tr -d "\"' "; }
bus=$(setting PM_I2C_BUS)
[ -e "/dev/i2c-${bus:-1}" ] || fail "/dev/i2c-${bus:-1} is missing: enable it with 'raspi-config nonint do_i2c 0', then reboot"
getent group i2c >/dev/null || fail "the 'i2c' group does not exist"

rm -rf /opt/pipower5-monitor/pipower5_monitor
mkdir -p /opt/pipower5-monitor
cp -r pipower5_monitor /opt/pipower5-monitor/
rm -rf /opt/pipower5-monitor/pipower5_monitor/__pycache__
chown -R root:root /opt/pipower5-monitor
chmod -R u=rwX,go=rX /opt/pipower5-monitor
install -m 644 systemd/pipower5-monitor.service /etc/systemd/system/
[ -e /etc/default/pipower5-monitor ] || cat > /etc/default/pipower5-monitor <<'EOF'
# Settings for PiPower 5 Monitor. After a change: sudo systemctl restart pipower5-monitor
#PM_PORT=8765
#PM_HOST=0.0.0.0
#PM_I2C_BUS=1
#PM_INTERVAL=5
#PM_WATCH_INTERVAL=0.1
#PM_DIP_PERCENT=5
#PM_BATTERY_WH=14.8
#PM_RETENTION_DAYS=0
#PM_NTFY_URL=https://ntfy.sh/a-long-name-that-is-hard-to-guess
#PM_ALERTS=lost,back,low
#PM_ALERT_LANGUAGE=en
EOF
chmod 600 /etc/default/pipower5-monitor  # the alert address is a secret
systemctl daemon-reload
systemctl enable --quiet pipower5-monitor
systemctl restart pipower5-monitor

port=$(setting PM_PORT)
host=$(setting PM_HOST)
case "$host" in ""|0.0.0.0) host=127.0.0.1; shown=$(hostname -I | cut -d' ' -f1) ;; *) shown=$host ;; esac
url="http://$host:${port:-8765}"
for _ in 1 2 3 4 5 6 7 8 9 10; do
    sleep 1
    if /usr/bin/python3 -c "import sys,urllib.request as u; u.urlopen(sys.argv[1], timeout=3)" "$url/healthz" 2>/dev/null; then
        echo "Running: http://$shown:${port:-8765}/"
        exit 0
    fi
done
echo "Installed, but it is not reading the UPS yet. Recent log:" >&2
journalctl -u pipower5-monitor -n 10 --no-pager >&2
exit 1
