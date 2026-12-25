import argparse
import logging
import os
import signal
import sys
import tempfile
import threading
import time

from . import __version__
from .device import DemoDevice, PiPower5
from .sampler import Sampler
from .store import Store
from .web import Server


def parse_args(argv=None):
    env = os.environ.get
    p = argparse.ArgumentParser(
        prog="pipower5-monitor",
        description="Read-only web dashboard with history for the SunFounder PiPower 5 UPS.",
        epilog="Every option can also be set with the environment variable in brackets.",
    )
    p.add_argument("--host", default=env("PM_HOST", "0.0.0.0"), help="listen address [PM_HOST]")
    p.add_argument("--port", type=int, default=env("PM_PORT", "8765"), help="listen port [PM_PORT]")
    p.add_argument("--db", default=env("PM_DB", "pipower5-monitor.db"), help="database file [PM_DB]")
    p.add_argument("--bus", type=int, default=env("PM_I2C_BUS", "1"), help="I2C bus [PM_I2C_BUS]")
    p.add_argument("--interval", type=float, default=env("PM_INTERVAL", "5"),
                   help="seconds between readings [PM_INTERVAL]")
    p.add_argument("--watch-interval", type=float, default=env("PM_WATCH_INTERVAL", "0.1"),
                   help="seconds between quick checks for short events, 0 = off [PM_WATCH_INTERVAL]")
    p.add_argument("--dip-percent", type=float, default=env("PM_DIP_PERCENT", "5"),
                   help="input voltage drop logged as a supply dip [PM_DIP_PERCENT]")
    p.add_argument("--battery-wh", type=float, default=env("PM_BATTERY_WH", "14.8"),
                   help="battery energy, for the runtime estimate [PM_BATTERY_WH]")
    p.add_argument("--retention-days", type=int, default=env("PM_RETENTION_DAYS", "0"),
                   help="delete history older than this, 0 = keep everything [PM_RETENTION_DAYS]")
    p.add_argument("--ntfy-url", default=env("PM_NTFY_URL", ""),
                   help="ntfy topic address for phone alerts, empty = off [PM_NTFY_URL]")
    p.add_argument("--ntfy-token", default=env("PM_NTFY_TOKEN", ""),
                   help="ntfy access token, if the topic needs one [PM_NTFY_TOKEN]")
    p.add_argument("--alerts", default=env("PM_ALERTS", "lost,back,low"),
                   help="which alerts to send: lost, back, low, separated by commas [PM_ALERTS]")
    p.add_argument("--alert-language", default=env("PM_ALERT_LANGUAGE", "en"),
                   help="language of the alerts, such as it or de [PM_ALERT_LANGUAGE]")
    p.add_argument("--test-alert", action="store_true", help="send a test alert and exit")
    p.add_argument("--demo", action="store_true", help="simulated data, no hardware needed")
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args(argv)
    if not 1 <= args.interval <= 60:
        p.error("--interval must be between 1 and 60")
    if args.watch_interval and not 0.05 <= args.watch_interval <= 60:
        p.error("--watch-interval must be 0, or between 0.05 and 60")
    if not 1 <= args.dip_percent <= 50:
        p.error("--dip-percent must be between 1 and 50")
    if args.ntfy_url and not args.ntfy_url.startswith(("https://", "http://")):
        p.error("--ntfy-url must start with https:// or http://")
    if args.test_alert and not args.ntfy_url:
        p.error("--test-alert needs --ntfy-url")
    return args


def make_notifier(args):
    if not args.ntfy_url:
        return None
    from .notify import Notifier  # loaded only when needed, to save memory

    try:
        return Notifier(args.ntfy_url, args.ntfy_token, args.alert_language, args.alerts)
    except ValueError as err:
        sys.exit(f"alerts: {err}")


def fill_demo(store, days=40):
    """Simulated history, so that the demo has something to show."""
    now = time.time()
    device = DemoDevice()
    sampler = Sampler(device, store, interval=60)
    read = device.read
    start = int(now - days * 86400)
    store.db.execute("PRAGMA synchronous = OFF")
    for ts in range(start, int(now), 60):
        device.read = lambda ts=ts: read(ts)
        sampler.tick(ts)
    sampler.flush()
    for days_ago, seconds in ((0.31, 0.8), (3.2, 2.4), (12.4, 1.1), (33.7, 4.3)):
        ts = now - days_ago * 86400
        store.update_outage(store.start_outage(ts, 99), 99, seconds * 5 / 3600, ts + seconds)
    for days_ago, seconds, volts in ((0.12, 0.6, 4.71), (0.55, 1.9, 4.52), (5.4, 0.4, 4.8), (35.1, 3.2, 4.44)):
        ts = now - days_ago * 86400
        store.add_dip(ts, ts + seconds, volts, 5.1)


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    log = logging.getLogger("pipower5-monitor")
    notifier = None if args.demo else make_notifier(args)
    if args.test_alert:
        try:
            notifier.send("alertTest", notifier.message("alertTest"))
        except Exception as err:
            sys.exit(f"alert not sent: {err}")
        print("alert sent")
        return
    if args.demo:
        folder = tempfile.TemporaryDirectory(prefix="pipower5-demo-")
        store, device = Store(os.path.join(folder.name, "demo.db")), DemoDevice()
        log.setLevel(logging.ERROR)
        fill_demo(store)
        log.setLevel(logging.INFO)
    else:
        store, device = Store(args.db), PiPower5(args.bus)
    sampler = Sampler(device, store, args.interval, args.battery_wh, args.retention_days,
                      args.watch_interval, args.dip_percent, notifier)
    if notifier:
        notifier.start()
    server = Server((args.host, args.port), sampler, store)

    def stop(*_):
        sampler.stop.set()
        threading.Thread(target=server.shutdown).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    thread = threading.Thread(target=sampler.run, name="sampler")
    thread.start()
    log.info("listening on http://%s:%d%s", args.host, args.port, " (demo)" if args.demo else "")
    server.serve_forever(poll_interval=0.5)
    thread.join()
    server.server_close()
    store.close()


if __name__ == "__main__":
    main()
