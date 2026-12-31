"""Polls the UPS, keeps the live state, and feeds the history."""

import logging
import sqlite3
import threading
import time
from collections import deque

from .device import DeviceError
from .store import SHORT_OUTAGE

log = logging.getLogger("pipower5-monitor")

# Share of the nominal battery energy that reaches the output (boost converter
# losses, cell ageing). Only used for the runtime estimate.
RUNTIME_EFFICIENCY = 0.85

# Supply dips: the input voltage is compared with its own recent average.
DIP_RECOVERED = 1  # seconds back to normal before a dip counts as finished
DIP_MAX = 60  # after this long, the lower voltage is accepted as the new normal
DIP_SETTLE = 10  # seconds; a USB-C supply starts at 5 V and takes a few to agree on 15 V
LOW_MARGIN = 10  # alert this many percentage points before the automatic shutdown
CLOCK_JUMP = 2  # seconds; smaller corrections of the clock do not matter
DIP_AVERAGE = 600  # seconds, how slowly the normal voltage follows the readings


class Sampler:
    def __init__(self, device, store, interval=5, battery_wh=14.8, retention_days=0,
                 watch_interval=0.1, dip_percent=5, notifier=None):
        self.device = device
        self.store = store
        self.interval = interval
        self.battery_wh = battery_wh
        self.retention_days = retention_days
        self.watch_interval = watch_interval
        self.dip_percent = dip_percent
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
        self.notifier = notifier
        self._outage = store.open_outage()  # "ours" is True if it began while this process was running
        self._closed = None  # the last finished outage
        self._unsaved = []  # finished outages still to be written
        self._storage_failing = False
        self._alerts = set()
        self._normal_v = None
        self._last_v = None  # previous (time, input voltage), None when unknown
        self._unplugged_at = None
        self._dip = None

    # --- live state, read by the web server ---

    def status(self):
        with self._lock:
            if self._status is None:
                return None
            age = time.monotonic() - self._last_ok
            return {**self._status, "age": round(age, 1), "stale": age > max(30, 4 * self.interval)}

    # --- sampling ---

    def watch(self, now=None):
        """A quick look between two full readings, to catch short events."""
        now = time.time() if now is None else now
        reading = self.device.read()
        if self._first or reading.plugged_in == (self._outage is not None):
            self.tick(now, reading)
        else:
            self._track_dip(now, reading)

    def _confirm(self, reading):
        on_battery = self._outage is not None
        if reading.plugged_in == on_battery or self._first:
            # The power state changed: confirm, so a glitch is not logged as an outage.
            if not self.device.demo:
                time.sleep(0.05)
            again = self.device.read()
            if again.plugged_in != reading.plugged_in:
                raise DeviceError("inconsistent power state, ignoring this reading")
            reading = again
        return reading

    def tick(self, now=None, reading=None):
        now = time.time() if now is None else now
        reading = self._confirm(reading or self.device.read())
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
        self._track_dip(now, reading)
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

    # --- storage: trouble here, such as a full disk, must not stop outages, alerts or live data ---

    def _save(self, write, *values):
        try:
            write(*values)
        except sqlite3.Error as err:
            if not self._storage_failing:
                log.error("cannot write the history: %s", err)
            self._storage_failing = True
            return False
        if self._storage_failing:
            log.info("the history is writable again")
        self._storage_failing = False
        return True

    def _write_outage(self, o):
        if o["id"] is None:
            o["id"] = self.store.start_outage(o["start"], o["battery_start"])
        end = None if o["end"] is None else max(o["start"], o["end"])
        self.store.update_outage(o["id"], o["battery"], o["wh"], end, o["approximate"], o["start"])

    def _save_outage(self, outage):
        saved = self._save(self._write_outage, outage)
        self._unsaved = [o for o in self._unsaved if o is not outage]
        if not saved and outage["end"] is not None:
            self._unsaved.append(outage)

    # --- outages ---

    def _track_outage(self, now, reading, output_wh):
        percent = reading.battery_percent
        outage = self._outage
        if outage is None:
            if not reading.plugged_in:
                self._outage = {"id": None, "start": now, "end": None, "battery_start": percent, "battery": percent,
                                "wh": 0.0, "approximate": False, "ours": True}
                self._alerts = set()
                log.warning("power lost, battery at %d%%", percent)
                self._save_outage(self._outage)
            return
        if self._first and not 0 <= now - outage["start"] < SHORT_OUTAGE:
            self._alerts.add("lost")  # announced before the restart: do not repeat it
        outage["wh"] += output_wh
        outage["battery"] = percent
        if reading.plugged_in:
            # On the very first reading the power came back while we were not running.
            outage["end"], outage["approximate"] = now, self._first
            self._outage, self._closed = None, outage
            log.warning("power restored, battery at %d%%", percent)
            self._alert_back(outage)
            self._save_outage(outage)
            return
        self._alert(now - outage["start"], outage["start"], percent)
        if len(self._rows) == 1:  # once a minute
            self._save_outage(outage)

    def _alert(self, seconds, start, percent):
        """Phone alerts. Outages of a few seconds are only logged."""
        if self.notifier is None or (seconds < SHORT_OUTAGE and "lost" not in self._alerts):
            return
        if "lost" not in self._alerts:
            self._alerts.add("lost")
            self.notifier.power_lost(start, percent)
        floor = self._shutdown_percent
        if floor is not None and percent <= floor + LOW_MARGIN and "low" not in self._alerts:
            self._alerts.add("low")
            self.notifier.battery_low(percent, floor)

    def _alert_back(self, outage):
        seconds = max(0, outage["end"] - outage["start"])
        if self.notifier and (seconds >= SHORT_OUTAGE or "lost" in self._alerts):
            self.notifier.power_back(outage["end"], seconds, outage["battery"])

    def clock_changed(self, jump):
        """The clock was set, typically a while after booting: correct the times noted before.

        A Raspberry Pi without a clock battery starts with an old time, so an outage
        that ended with a full shutdown would otherwise look too short.
        """
        self._dip = self._last_v = None
        if self._outage:
            if self._outage["ours"]:
                self._outage["start"] += jump
                self._save_outage(self._outage)
        elif self._closed:
            outage = self._closed
            outage["end"] += jump
            if outage["ours"]:
                outage["start"] += jump
            self._save_outage(outage)
            if abs(jump) >= 60:
                self._alert_back(outage)

    def _track_dip(self, now, reading):
        """Log when the power supply sags without failing. Needs two low readings in a row."""
        if not reading.plugged_in:
            # The voltage also falls at the start of an outage: that is not a separate dip.
            if self._dip and now - self._dip["start"] > 3:
                self._end_dip(now)
            self._dip = self._last_v = None
            self._unplugged_at = now
            return
        if self._unplugged_at is not None and 0 <= now - self._unplugged_at < DIP_SETTLE:
            return
        self._unplugged_at = None
        volts, last = reading.input_voltage, self._last_v
        self._last_v = (now, volts)
        if self._normal_v is None:
            self._normal_v = volts
        if last is None:
            return
        low = self._normal_v * (1 - self.dip_percent / 100)
        dip = self._dip
        if dip is None:
            if max(volts, last[1]) < low:
                self._dip = {"start": last[0], "lowest": min(volts, last[1]), "end": None}
            elif min(volts, last[1]) > self._normal_v * 1.05:  # the supply switched to a higher voltage
                self._normal_v = min(volts, last[1])
            elif volts >= low:
                weight = min(1, max(0, now - last[0]) / DIP_AVERAGE)
                self._normal_v += (volts - self._normal_v) * weight
            return
        dip["lowest"] = min(dip["lowest"], volts)
        if volts >= (low + self._normal_v) / 2:
            dip["end"] = dip["end"] or now
            if not 0 <= now - dip["end"] < DIP_RECOVERED:
                self._end_dip(dip["end"])
        else:
            dip["end"] = None
            if not 0 <= now - dip["start"] < DIP_MAX:
                self._end_dip(now)
                self._normal_v = volts

    def _end_dip(self, end):
        dip, self._dip = self._dip, None
        if end > dip["start"]:  # otherwise the clock was changed
            self._save(self.store.add_dip, dip["start"], end, dip["lowest"], self._normal_v)
            log.warning("supply dip: %.2f V instead of %.2f V for %.1f s",
                        dip["lowest"], self._normal_v, end - dip["start"])

    def _each_minute(self, now):
        try:
            self._shutdown_percent = self.device.read_shutdown_percent()
        except DeviceError as err:
            log.debug("shutdown percentage: %s", err)
        if self._minute is None or int(now) // 86400 != self._minute // 86400:
            self._save(self.store.prune, self.retention_days, now)
        for outage in self._unsaved:
            self._save_outage(outage)

    def flush(self):
        """Write the readings collected so far as one row."""
        if not self._rows:
            return
        rows, self._rows = self._rows, []
        readings = [row[0] for row in rows]
        n = len(readings)
        self._save(
            self.store.add_minute,
            self._minute,
            n,
            sum(r.battery_percent for r in readings) / n,
            sum(r.battery_voltage for r in readings) / n,
            sum(r.input_power for r in readings) / n,
            sum(r.output_power for r in readings) / n,
            max(r.output_power for r in readings),
            sum(row[1] for row in rows),
            sum(row[2] for row in rows),
        )

    def finish(self):
        """Write what is still in memory, before stopping."""
        self.flush()
        if self._dip and self._last_v:
            self._end_dip(self._dip["end"] or self._last_v[0])
        for outage in [*self._unsaved, *([self._outage] if self._outage else [])]:
            self._save_outage(outage)

    def run(self):
        next_tick = 0
        offset = time.time() - time.monotonic()
        while not self.stop.is_set():
            started, now = time.monotonic(), time.time()
            jump, offset = now - started - offset, now - started
            pause = min(self.watch_interval or self.interval, self.interval)
            try:
                if abs(jump) > CLOCK_JUMP:
                    self.clock_changed(jump)
                if started >= next_tick:
                    next_tick = started + self.interval - pause / 2
                    self.tick(now)
                else:
                    self.watch(now)
                if self._failing:
                    log.info("UPS is readable again")
                self._failing = False
            except DeviceError as err:
                if self._failing:
                    pause = min(1, self.interval)
                else:  # a single bad reading: look again at once, the power may be flickering
                    log.error("cannot read the UPS: %s", err)
                    pause = min(1, pause)
                self._failing = True
            except Exception:
                log.exception("sampling failed")
                pause = self.interval
            self.stop.wait(max(0.02, pause - (time.monotonic() - started)))
        self.finish()
