# Changelog

## 1.3.1

- Fixed: the first seconds after the power came back could be logged as a supply dip.

## 1.3.0

- New setting `PM_ALERTS`: choose which phone alerts to receive.
- The "power came back" alert also says at what time.
- Alerts arrive sooner when the connection returns after a long outage.

## 1.2.0

- Optional phone alerts through ntfy: power lost, power back, battery almost empty. Off unless `PM_NTFY_URL` is set.
- New settings `PM_NTFY_URL`, `PM_NTFY_TOKEN` and `PM_ALERT_LANGUAGE`; new option `--test-alert`.
- The installer makes `/etc/default/pipower5-monitor` readable by root only.

## 1.1.0

- Short interruptions: the board is checked 10 times a second, and durations have tenths of a second.
- Supply dips: drops in the voltage from the power adapter are logged.
- Monthly summary of outages and dips.
- New settings `PM_WATCH_INTERVAL` and `PM_DIP_PERCENT`.
- API: `/api/history` also returns `dips` and `months`; outage times can now have decimals.

The existing history is kept.

## 1.0.0

First release: live state, history, outage log, JSON API, native and Docker installation, demo mode.
