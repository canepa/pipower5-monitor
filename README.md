# PiPower 5 Monitor

A lightweight, **read-only** web dashboard with history for the [SunFounder PiPower 5](https://www.sunfounder.com/) UPS for Raspberry Pi.

*[Leggi in italiano](README.it.md)*

![Dashboard with simulated data](docs/screenshot.png)

- **Live state**: battery, power source, input and output power, estimated runtime
- **History**: power and battery charts by day, week, month and year, energy used
- **Outage log**: start, duration, battery and energy used, even if the Pi restarts in the middle of one. Interruptions of a fraction of a second are caught too
- **Supply dips**: when the voltage from the power adapter sags without failing
- **Phone alerts** (optional): power lost, power back, battery almost empty, through [ntfy](https://ntfy.sh)
- **Monthly summary**: outages, total time, longest one and supply dips
- **Light**: about 25 MB of RAM, one small SQLite file, no Python packages to install
- **Safe to leave on**: it cannot change settings or shut anything down, and it runs without root
- Works on phones, follows the light or dark theme, in 10 languages
- JSON API, ready for [Homepage](https://gethomepage.dev) and similar tools

> Unofficial project, not affiliated with SunFounder. It **does not replace** SunFounder's `pipower5` service, which handles the safe shutdown when the battery runs low: keep it installed. The two run side by side.

## Requirements

- Raspberry Pi with a PiPower 5 and I2C enabled (`sudo raspi-config nonint do_i2c 0`, then reboot)
- Raspberry Pi OS or another Debian-based system with systemd and Python 3.9+, **or** Docker

Developed and tested on a Raspberry Pi 5 with Debian 13. Other UPS models are not supported.

## Install

### Native (recommended)

```sh
git clone https://github.com/canepa/pipower5-monitor.git
cd pipower5-monitor
sudo ./install.sh
```

Then open `http://<address of the Pi>:8765/`. To update, run `git pull` and `sudo ./install.sh` again: the history is kept.

To remove it, run `sudo ./uninstall.sh`. Add `--purge` to delete the history and the settings too.

### Docker

```sh
mkdir pipower5-monitor && cd pipower5-monitor
curl -fLO https://raw.githubusercontent.com/canepa/pipower5-monitor/main/compose.yaml
echo "I2C_GID=$(stat -c %g /dev/i2c-1)" > .env
echo "TZ=$(timedatectl show -p Timezone --value 2>/dev/null || echo UTC)" >> .env
docker compose up -d
```

The ready-made image runs on 64-bit and 32-bit (ARMv7) Raspberry Pi OS. To update: `docker compose pull && docker compose up -d`.

The container is not privileged: it only gets `/dev/i2c-1`, runs as an unprivileged user and has a read-only file system. The history is in the `data` volume.

Which one? They do the same things. Native is a little lighter; Docker is handy if you already manage everything with containers. Do not run both on the same port.

### Try it without the hardware

```sh
python3 -m pipower5_monitor --demo
```

Then open `http://localhost:8765/`. The data is simulated, and the page says so.

## Settings

Native: edit `/etc/default/pipower5-monitor`, then `sudo systemctl restart pipower5-monitor`. Docker: add them under `environment` in `compose.yaml`.

| Variable | Default | Meaning |
|---|---|---|
| `PM_PORT` | `8765` | Port |
| `PM_HOST` | `0.0.0.0` | Listen address. `127.0.0.1` = this computer only |
| `PM_INTERVAL` | `5` | Seconds between full readings (1-60) |
| `PM_WATCH_INTERVAL` | `0.1` | Seconds between the quick checks that catch short events. `0` = off |
| `PM_DIP_PERCENT` | `5` | Drop in the input voltage that is logged as a supply dip (1-50) |
| `PM_RETENTION_DAYS` | `0` | Delete history older than this. `0` = keep everything |
| `PM_BATTERY_WH` | `14.8` | Battery energy, used for the runtime estimate |
| `PM_NTFY_URL` | empty | ntfy topic address for phone alerts. Empty = off |
| `PM_NTFY_TOKEN` | empty | ntfy access token, only if your topic needs one |
| `PM_ALERTS` | `lost,back,low` | Which alerts to send: power lost, power back, battery almost empty |
| `PM_ALERT_LANGUAGE` | `en` | Language of the alerts: `en`, `it`, `de`, `fr`, `es`, `pt`, `nl`, `pl`, `ja`, `zh` |
| `PM_I2C_BUS` | `1` | I2C bus number |
| `PM_DB` | set by the installer | Database file |

With Docker, change the port in `ports` rather than with `PM_PORT`.

## Phone alerts

1. Install the free [ntfy](https://ntfy.sh) app on the phone and subscribe to a topic with a long name that is hard to guess. Anyone who knows the name can read the alerts and send fake ones, so treat it like a password.
2. Set `PM_NTFY_URL=https://ntfy.sh/<your topic>` and, if you like, `PM_ALERT_LANGUAGE`, then restart. Your own ntfy server works too.
3. Send a test:

```sh
# Native
sudo sh -c 'set -a; . /etc/default/pipower5-monitor; cd /opt/pipower5-monitor; python3 -B -m pipower5_monitor --test-alert'
# Docker
docker exec pipower5-monitor python3 -m pipower5_monitor --test-alert
```

You get an alert when the power has been out for 10 seconds, when it comes back, and when the battery is within 10 points of the automatic shutdown. Shorter interruptions are only logged. The text contains the time or duration and the battery level, nothing else.

During an outage the alert can only leave if the router and the Internet connection still work. Otherwise the program keeps trying for 24 hours, and you get only the latest news once the connection is back. If your router has no UPS, that is the "power came back" alert, with the time and the length of the outage; you can set `PM_ALERTS=back,low`.

## Languages

The page follows the browser's language: English, Italian, German, French, Spanish, Portuguese, Dutch, Polish, Japanese and Simplified Chinese. Any other language gets English. To use a different one, pick it from the menu at the top right: the choice is remembered in that browser. For a link in a fixed language, add it to the address: `http://<address>:8765/?lang=de`.

Corrections and new languages are welcome: they are all in [`i18n.js`](pipower5_monitor/static/i18n.js), and the tests check that nothing is missing.

## Homepage widget

```yaml
- PiPower 5:
    icon: mdi-battery
    href: http://192.168.1.10:8765/
    widget:
      type: customapi
      url: http://192.168.1.10:8765/api/status
      refreshInterval: 15000
      mappings:
        - { field: battery_percent, label: Battery, format: text, suffix: "%" }
        - field: source
          label: Source
          format: text
          remap:
            - { value: ac, to: Mains }
            - { value: battery, to: Battery }
        - { field: input_power, label: Input, format: text, suffix: W }
        - { field: output_power, label: Output, format: text, suffix: W }
```

## API

| Path | Returns |
|---|---|
| `/api/status` | The latest reading. 503 if the UPS has not been readable for a while |
| `/api/history?range=day` | Points, totals, outages, the latest 100 supply dips, and the last 12 months. `range`: `day`, `week`, `month`, `year` |
| `/healthz` | 200 while the UPS is being read, otherwise 503 |

Units are V, A, W and Wh; times are Unix timestamps. `source` is `ac` or `battery`. `battery_current` is negative while discharging.

## Security

Nothing is sent anywhere unless you turn on the phone alerts. The page has no login. Anyone who can reach the port can see the UPS data, but cannot change anything: the server only answers GET and HEAD, and the program never writes settings to the board. Do not expose it directly to the Internet; put it behind a reverse proxy with authentication, or a VPN. It works under a subpath too, as long as the proxy strips the prefix and the address ends with `/`.

## How it works

Every 5 seconds the program reads one 25-byte block of registers from the board (I2C address `0x5C`). In between it takes a quick look 10 times a second, about as often as the board refreshes its values, which costs well under 1% of one CPU core on a Pi 5. Readings are averaged and saved once a minute, which keeps SSD and SD card writes low. A change in the power state is confirmed by a second reading before it is logged, and the start and end of an outage are saved immediately.

Good to know:

- The board sits after the power adapter, so it sees what gets through it. Very short mains interruptions that the adapter absorbs do not show up, and mains voltage, frequency and noise are not measured.
- Interruptions shorter than about 0.2 seconds can be missed, and durations are accurate to about 0.2 seconds.
- A supply dip is a drop of at least 5% from the recent average input voltage. If it lasts more than a minute, the lower voltage is taken as the new normal. A dip often points to a weak adapter or cable.
- If the Pi was off when the power came back, the end of the outage is the time it restarted, marked "approx.".
- The battery percentage is the board's own figure. It dips under load and recovers as soon as the power is back, so after a short outage the drop looks larger than the energy really used.
- The runtime is a rough estimate: nominal battery energy down to the shutdown threshold, minus 15% for losses, at the average load of the last minute.
- Power readings come from the board, with its accuracy. Do not use them for billing.

To back up the history while the service is running:

```sh
sudo python3 -c "import sqlite3; sqlite3.connect('/var/lib/pipower5-monitor/pipower5-monitor.db').backup(sqlite3.connect('/root/pipower5-monitor-backup.db'))"
```

## Problems

| Symptom | What to do |
|---|---|
| "No data from the UPS" | Read the log with `journalctl -u pipower5-monitor -n 20`, or `docker logs pipower5-monitor` |
| `No such file or directory` in the log | I2C is off, or the bus is not number 1: check `ls /dev/i2c-*` |
| `Permission denied` in the log (Docker) | `I2C_GID` in `.env` does not match `stat -c %g /dev/i2c-1` |
| `Address already in use` | Another program uses the port: change `PM_PORT` |

## Development

```sh
python3 -m unittest
```

No dependencies and no build step. Pushing a tag such as `v1.0.0` to GitHub publishes the Docker image to the repository's container registry and creates the GitHub Release, with the notes from `CHANGELOG.md`.

## License

[MIT](LICENSE). The register map was worked out from SunFounder's open source [`pipower5`](https://github.com/sunfounder/pipower5) software; no code from it is included.
