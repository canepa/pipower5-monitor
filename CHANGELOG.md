# Changelog

## 1.3.2

- Fixed: with a full disk, outages were not detected, no alerts were sent and the page kept showing old values.
- Fixed: in Docker, the month and year views stopped working after a few weeks of history.
- Fixed: an outage that ended with a full shutdown could look too short, because the Raspberry Pi started
  with an old time. The history is now corrected when the clock is set, and so is the alert.
- Fixed alerts: "power is back" could be sent many times, "power is out" could arrive when the power was
  already back, and an alert was lost if the ntfy server answered with a redirect.
- Fixed: when the connection hangs, the page now says so instead of showing old values as current.
- Fixed: very short interruptions could be missed in the second after a bad reading.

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
