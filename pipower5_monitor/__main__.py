import argparse
import logging
import os
import signal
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
    p.add_argument("--battery-wh", type=float, default=env("PM_BATTERY_WH", "14.8"),
                   help="battery energy, for the runtime estimate [PM_BATTERY_WH]")
    p.add_argument("--retention-days", type=int, default=env("PM_RETENTION_DAYS", "0"),
                   help="delete history older than this, 0 = keep everything [PM_RETENTION_DAYS]")
    p.add_argument("--demo", action="store_true", help="simulated data, no hardware needed")
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args(argv)
    if not 1 <= args.interval <= 60:
        p.error("--interval must be between 1 and 60")
    return args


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


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    log = logging.getLogger("pipower5-monitor")
    if args.demo:
        folder = tempfile.TemporaryDirectory(prefix="pipower5-demo-")
        store, device = Store(os.path.join(folder.name, "demo.db")), DemoDevice()
        log.setLevel(logging.ERROR)
        fill_demo(store)
        log.setLevel(logging.INFO)
    else:
        store, device = Store(args.db), PiPower5(args.bus)
    sampler = Sampler(device, store, args.interval, args.battery_wh, args.retention_days)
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
