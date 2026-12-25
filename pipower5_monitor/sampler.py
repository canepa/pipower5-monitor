"""Polls the UPS, keeps the live state, and feeds the history."""

import logging
import threading
import time
from collections import deque

from .device import DeviceError

log = logging.getLogger("pipower5-monitor")

# Share of the nominal battery energy that reaches the output (boost converter
# losses, cell ageing). Only used for the runtime estimate.
RUNTIME_EFFICIENCY = 0.85


class Sampler:
    def __init__(self, device, store, interval=5, battery_wh=14.8, retention_days=0):
        self.device = device
        self.store = store
        self.interval = interval
        self.battery_wh = battery_wh
        self.retention_days = retention_days
        self.stop = threading.Event()
        self._lock = threading.Lock()
        self._status = None
        self._last_ok = None
        self._last_ts = None
        self._minute = None
        self._rows = []
        self._recent = deque(maxlen=max(1, round(60 / interval)))
        self._shutdown_percent = None
        self._failing = False
        self._first = True
        self._outage = store.open_outage()

    # --- live state, read by the web server ---

    def status(self):
        with self._lock:
            if self._status is None:
                return None
            age = time.monotonic() - self._last_ok
            return {**self._status, "age": round(age, 1), "stale": age > max(30, 4 * self.interval)}

    # --- sampling ---

    def _read(self):
        reading = self.device.read()
        on_battery = self._outage is not None
        if reading.plugged_in == on_battery or self._first:
            # The power state changed: confirm, so a glitch is not logged as an outage.
            if not self.device.demo:
                time.sleep(0.2)
            again = self.device.read()
            if again.plugged_in != reading.plugged_in:
                raise DeviceError("inconsistent power state, ignoring this reading")
            reading = again
        return reading

    def tick(self, now=None):
        now = time.time() if now is None else now
        reading = self._read()
        elapsed = 0 if self._last_ts is None else now - self._last_ts
        if not 0 <= elapsed <= 4 * self.interval:  # gap, or the clock was changed
            elapsed = 0
        self._last_ts = now
        input_wh = reading.input_power * elapsed / 3600
        output_wh = reading.output_power * elapsed / 3600

        minute = int(now // 60 * 60)
        if self._minute is not None and minute != self._minute:
            self.flush()
            self._each_minute(now)
        elif self._minute is None:
            self._each_minute(now)
        self._minute = minute
        self._rows.append((reading, input_wh, output_wh))
        self._track_outage(now, reading, output_wh)
        self._first = False

        self._recent.append(reading.output_power)
        with self._lock:
            self._last_ok = time.monotonic()
            self._status = self._describe(now, reading)

    def _describe(self, now, reading):
        load = sum(self._recent) / len(self._recent)
        floor = self._shutdown_percent or 0
        runtime = None
        if load > 0.1:
            usable = self.battery_wh * max(0, reading.battery_percent - floor) / 100
            runtime = round(usable * RUNTIME_EFFICIENCY / load * 60)
        return {
            "time": int(now),
            "battery_percent": reading.battery_percent,
            "battery_voltage": round(reading.battery_voltage, 2),
            "battery_current": round(reading.battery_current, 2),
            "source": "ac" if reading.plugged_in else "battery",
            "charging": reading.charging,
            "input_voltage": round(reading.input_voltage, 2),
            "input_current": round(reading.input_current, 2),
            "input_power": round(reading.input_power, 1),
            "output_voltage": round(reading.output_voltage, 2),
            "output_current": round(reading.output_current, 2),
            "output_power": round(reading.output_power, 1),
            "shutdown_percent": self._shutdown_percent,
            "runtime_minutes": runtime,
            "demo": self.device.demo,
        }

    def _track_outage(self, now, reading, output_wh):
        if self._outage is None:
            if not reading.plugged_in:
                self._outage = (self.store.start_outage(now, reading.battery_percent), 0.0)
                log.warning("power lost, battery at %d%%", reading.battery_percent)
            return
        outage_id, used = self._outage[0], self._outage[1] + output_wh
        self._outage = (outage_id, used)
        if reading.plugged_in:
            # On the very first reading the power came back while we were not running.
            self.store.update_outage(outage_id, reading.battery_percent, used, now, self._first)
            self._outage = None
            log.warning("power restored, battery at %d%%", reading.battery_percent)
        elif len(self._rows) == 1:  # once a minute
            self.store.update_outage(outage_id, reading.battery_percent, used)

    def _each_minute(self, now):
        try:
            self._shutdown_percent = self.device.read_shutdown_percent()
        except DeviceError as err:
            log.debug("shutdown percentage: %s", err)
        if self._minute is None or int(now) // 86400 != self._minute // 86400:
            self.store.prune(self.retention_days, now)

    def flush(self):
        """Write the readings collected so far as one row."""
        if not self._rows:
            return
        readings = [row[0] for row in self._rows]
        n = len(readings)
        self.store.add_minute(
            self._minute,
            n,
            sum(r.battery_percent for r in readings) / n,
            sum(r.battery_voltage for r in readings) / n,
            sum(r.input_power for r in readings) / n,
            sum(r.output_power for r in readings) / n,
            max(r.output_power for r in readings),
            sum(row[1] for row in self._rows),
            sum(row[2] for row in self._rows),
        )
        self._rows = []

    def run(self):
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                self.tick()
                if self._failing:
                    log.info("UPS is readable again")
                self._failing = False
            except DeviceError as err:
                if not self._failing:
                    log.error("cannot read the UPS: %s", err)
                self._failing = True
            except Exception:  # e.g. disk full: keep serving live data
                log.exception("sampling failed")
            self.stop.wait(max(0.1, self.interval - (time.monotonic() - started)))
        self.flush()
