import contextlib
import json
import os
import re
import socket
import sqlite3
import struct
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from pipower5_monitor.device import DemoDevice, DeviceError, Reading, parse_block
from pipower5_monitor.notify import Notifier
from pipower5_monitor.sampler import Sampler
from pipower5_monitor.store import Store
from pipower5_monitor.web import Server

T0 = 1_800_000_000 // 60 * 60


def block(percent=99, plugged=1, charging=0, battery_ma=-250):
    data = bytearray(25)
    struct.pack_into("<HHHHHh", data, 0, 15030, 356, 5300, 908, 8288, battery_ma)
    data[12], data[16], data[18] = percent, plugged, charging
    return bytes(data)


class FakeDevice:
    demo = True  # skips the confirmation delay

    def __init__(self):
        self.percent, self.plugged, self.volts = 90, True, 5.0
        self.queue = []

    def read(self):
        plugged = self.queue.pop(0) if self.queue else self.plugged
        return Reading(self.percent, 8.0, 0.0, self.volts, 2.0 if plugged else 0.0, 5.0, 1.2, plugged, False)

    def read_shutdown_percent(self):
        return 25


class ParseTest(unittest.TestCase):
    def test_values(self):
        r = parse_block(block())
        self.assertEqual((r.battery_percent, r.battery_voltage, r.battery_current), (99, 8.288, -0.25))
        self.assertAlmostEqual(r.input_power, 5.35, 2)
        self.assertAlmostEqual(r.output_power, 4.81, 2)
        self.assertTrue(r.plugged_in)
        self.assertFalse(r.charging)

    def test_garbage_is_rejected(self):
        for bad in (bytes(25), b"\xff" * 25, b"\x01" * 3, block(percent=101)):
            with self.assertRaises(DeviceError):
                parse_block(bad)


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "data", "test.db")
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.close())
        self.device = FakeDevice()
        self.sampler = Sampler(self.device, self.store, interval=5)

    def run_ticks(self, start, seconds, sampler=None):
        for ts in range(start, start + seconds, 5):
            (sampler or self.sampler).tick(ts)


class HistoryTest(Base):
    def test_energy_and_averages(self):
        self.run_ticks(T0, 3600)
        self.sampler.flush()
        h = self.store.history("day", T0 + 3600)
        self.assertEqual(len(h["points"]), 60)
        self.assertAlmostEqual(h["summary"]["output_wh"], 6, 1)
        self.assertAlmostEqual(h["summary"]["input_wh"], 10, 1)
        self.assertEqual(h["summary"]["output_avg_w"], 6)

    def test_restart_within_a_minute_merges(self):
        self.run_ticks(T0, 30)
        self.sampler.flush()
        self.device.percent = 80
        second = Sampler(self.device, self.store, interval=5)
        self.run_ticks(T0 + 30, 30, second)
        second.flush()
        points = self.store.history("day", T0 + 60)["points"]
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0][1], 85)

    def test_gaps_and_clock_changes_add_no_energy(self):
        self.sampler.tick(T0)
        self.sampler.tick(T0 + 7200)
        self.sampler.tick(T0 + 3600)
        self.sampler.flush()
        self.assertEqual(self.store.history("day", T0 + 7300)["summary"]["output_wh"], 0)

    def test_empty(self):
        h = self.store.history("year", T0)
        self.assertEqual((h["points"], h["summary"]["output_wh"]), ([], None))

    def test_number_of_points_is_limited(self):
        with self.store.db:
            self.store.db.executemany(
                "INSERT INTO minutes VALUES (?,12,99,8,6,5,7,0.1,0.08)",
                ((T0 - i * 60,) for i in range(1, 366 * 1440, 7)),
            )
        for name in ("day", "week", "month", "year"):
            self.assertLessEqual(len(self.store.history(name, T0)["points"]), 402)

    def test_retention(self):
        self.run_ticks(T0, 120)
        self.sampler.flush()
        self.store.prune(0, T0 + 10 * 86400)
        self.assertEqual(len(self.store.history("month", T0 + 10 * 86400)["points"]), 1)
        self.store.prune(5, T0 + 10 * 86400)
        self.assertEqual(self.store.history("month", T0 + 10 * 86400)["points"], [])


class OutageTest(Base):
    def outages(self, now=T0 + 4000):
        return self.store.history("day", now)["outages"]

    def test_outage_is_recorded(self):
        self.run_ticks(T0, 60)
        self.device.plugged = False
        self.run_ticks(T0 + 60, 300)
        self.device.percent = 84
        self.device.plugged = True
        self.run_ticks(T0 + 360, 60)
        (o,) = self.outages()
        self.assertEqual((o["end"] - o["start"], o["battery_start"], o["battery_end"]), (300, 90, 84))
        self.assertAlmostEqual(o["output_wh"], 0.5, 1)
        self.assertFalse(o["approximate"])

    def test_glitch_is_ignored(self):
        self.run_ticks(T0, 60)
        self.device.queue = [False, True]
        with self.assertRaises(DeviceError):
            self.sampler.tick(T0 + 60)
        self.assertEqual(self.outages(), [])

    def test_outage_survives_a_restart(self):
        self.device.plugged = False
        self.run_ticks(T0, 120)
        second = Sampler(self.device, self.store, interval=5)
        self.run_ticks(T0 + 200, 60, second)
        self.assertEqual(len(self.outages()), 1)
        self.assertIsNone(self.outages()[0]["end"])
        self.device.plugged = True
        third = Sampler(self.device, self.store, interval=5)
        third.tick(T0 + 1000)
        (o,) = self.outages()
        self.assertEqual((o["end"], o["approximate"]), (T0 + 1000, True))


    def test_short_outage_is_caught_between_readings(self):
        self.sampler.tick(T0)
        self.sampler.watch(T0 + 1)
        self.device.plugged = False
        self.sampler.watch(T0 + 1.2)
        self.sampler.watch(T0 + 1.3)
        self.device.plugged = True
        self.sampler.watch(T0 + 2)
        (o,) = self.outages()
        self.assertAlmostEqual(o["end"] - o["start"], 0.8, 2)
        (month,) = self.store.history("day", T0 + 4000)["months"]
        self.assertEqual((month["outages"], month["short"], month["outage_seconds"]), (1, 1, 0.8))


class DipTest(Base):
    def feed(self, start, volts, step=0.1):
        for i, v in enumerate(volts):
            self.device.volts = v
            self.sampler.watch(start + i * step)

    def dips(self):
        return self.store.history("day", T0 + 4000)["dips"]

    def test_dip_is_recorded(self):
        self.feed(T0, [15] * 20 + [14, 13.5, 13.8] + [15] * 5 + [13.9] * 2 + [15] * 20)
        (d,) = self.dips()  # two drops less than a second apart are one dip
        self.assertAlmostEqual(d["end"] - d["start"], 1.0, 2)
        self.assertEqual((d["lowest_v"], round(d["normal_v"], 1)), (13.5, 15))
        summary = self.store.history("day", T0 + 4000)["summary"]
        self.assertEqual((summary["dips"], summary["dip_lowest_v"]), (1, 13.5))

    def test_noise_and_single_bad_readings_are_ignored(self):
        self.feed(T0, [15, 14.6, 15.2, 14.5] * 10 + [2] + [15] * 20 + [25] + [15] * 20)
        self.assertEqual(self.dips(), [])

    def test_outage_is_not_also_a_dip(self):
        self.feed(T0, [15] * 20 + [12, 9])
        self.device.plugged = False
        self.feed(T0 + 2.2, [1] * 20)
        self.device.plugged = True
        self.feed(T0 + 4.2, [5.1] * 40 + [15] * 100)  # USB-C negotiation, as seen on a real board
        history = self.store.history("day", T0 + 4000)
        self.assertEqual((len(history["dips"]), len(history["outages"])), (0, 1))

    def test_lasting_change_becomes_the_new_normal(self):
        self.feed(T0, [15] * 5 + [9] * 200, step=1)
        (d,) = self.dips()
        self.assertAlmostEqual(d["end"] - d["start"], 60, 0)
        self.feed(T0 + 300, [15] * 5 + [14] * 5 + [15] * 5, step=1)  # and back up
        self.assertEqual(len(self.dips()), 2)

    def test_months(self):
        self.sampler.tick(T0 - 70 * 86400)
        self.sampler.flush()
        self.store.add_dip(T0 - 40 * 86400, T0 - 40 * 86400 + 1, 13, 15)
        months = self.store.history("day", T0)["months"]
        self.assertIn(len(months), (3, 4))
        self.assertEqual(sum(m["dips"] for m in months), 1)
        self.assertEqual(months[0]["month"], time.strftime("%Y-%m", time.localtime(T0)))


class AlertTest(Base):
    def setUp(self):
        super().setUp()
        self.sent = sent = []

        class Recorder:
            def __getattr__(self, name):
                return lambda *values: sent.append((name, *values))

        self.sampler.notifier = self.recorder = Recorder()

    def test_outage(self):
        self.run_ticks(T0, 60)
        self.device.plugged = False
        self.run_ticks(T0 + 60, 60)
        self.device.percent = 34
        self.run_ticks(T0 + 120, 60)
        self.device.plugged = True
        self.run_ticks(T0 + 180, 60)
        self.assertEqual(self.sent, [
            ("power_lost", T0 + 60, 90), ("battery_low", 34, 25), ("power_back", T0 + 180, 120, 34)])

    def test_short_outage_is_silent(self):
        self.run_ticks(T0, 60)
        self.device.plugged = False
        self.sampler.tick(T0 + 60)
        self.device.plugged = True
        self.run_ticks(T0 + 65, 60)
        self.assertEqual(self.sent, [])

    def test_restart_during_an_outage(self):
        self.device.plugged = False
        self.run_ticks(T0, 60)
        self.sent.clear()
        second = Sampler(self.device, self.store, interval=5, notifier=self.recorder)
        self.run_ticks(T0 + 60, 30, second)
        self.device.plugged = True
        second.tick(T0 + 100)
        self.assertEqual(self.sent, [("power_back", T0 + 100, 100, 90)])


class NotifierTest(unittest.TestCase):
    def test_retries_and_sends_only_the_latest(self):
        received, answers, done = [], [503, 200], threading.Event()

        class Ntfy(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                received.append((self.path, self.headers["Authorization"], self.headers["Priority"], body))
                self.send_response(answers.pop(0))
                self.send_header("Content-Length", "0")
                self.end_headers()
                if not answers:
                    done.set()

        with HTTPServer(("127.0.0.1", 0), Ntfy) as server:
            threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
            notifier = Notifier(f"http://127.0.0.1:{server.server_port}/topic", "secret", "it")
            notifier.first_wait = 0.05
            notifier.power_lost(T0, 97)
            notifier.power_back(T0, 3900, 80)
            notifier.start()
            self.assertTrue(done.wait(5))
            server.shutdown()
        clock = time.strftime("%H:%M", time.localtime(T0))
        expected = ("/topic", "Bearer secret", "default", 
                    f"Corrente tornata alle {clock}, dopo 1 h 5 min. Batteria al 80%.")
        self.assertEqual(received, [expected] * 2)

    def test_only_the_chosen_alerts(self):
        notifier = Notifier("http://127.0.0.1/x", events="back, low")
        notifier.power_lost(T0, 97)
        self.assertIsNone(notifier._pending)
        notifier.power_back(T0, 60, 90)
        self.assertEqual(notifier._pending[0], "alertBack")
        with self.assertRaises(ValueError):
            Notifier("http://127.0.0.1/x", events="back,lots")

    def test_unknown_language(self):
        with self.assertRaises(ValueError):
            Notifier("http://127.0.0.1/x", language="xx")


class UpgradeTest(unittest.TestCase):
    def test_database_from_1_0(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "old.db")
            with contextlib.closing(sqlite3.connect(path)) as db:
                db.executescript("""
                    CREATE TABLE minutes (ts INTEGER PRIMARY KEY, n INTEGER NOT NULL, battery REAL NOT NULL,
                        battery_v REAL NOT NULL, input_w REAL NOT NULL, output_w REAL NOT NULL,
                        output_max REAL NOT NULL, input_wh REAL NOT NULL, output_wh REAL NOT NULL);
                    CREATE TABLE outages (id INTEGER PRIMARY KEY, start INTEGER NOT NULL, end INTEGER,
                        battery_start INTEGER NOT NULL, battery_end INTEGER NOT NULL,
                        output_wh REAL NOT NULL DEFAULT 0, approximate INTEGER NOT NULL DEFAULT 0);
                    PRAGMA user_version = 1;""")
                db.execute("INSERT INTO outages VALUES (1,?,?,97,94,0.06,0)", (T0, T0 + 56))
                db.commit()
            store = Store(path)
            history = store.history("day", T0 + 100)
            store.close()
            self.assertEqual((history["summary"]["outage_seconds"], history["dips"]), (56, []))


class WebTest(Base):
    def setUp(self):
        super().setUp()
        self.server = Server(("127.0.0.1", 0), self.sampler, self.store)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path, method="GET"):
        request = urllib.request.Request(self.url + path, method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as err:
            with err:
                return err.code, err.read()

    def test_pages_and_errors(self):
        self.assertEqual(self.get("/healthz")[0], 503)
        self.assertEqual(self.get("/api/status")[0], 503)
        self.sampler.tick()
        self.assertEqual(self.get("/healthz")[0], 200)
        status = json.loads(self.get("/api/status")[1])
        self.assertEqual((status["battery_percent"], status["source"]), (90, "ac"))
        self.assertEqual(status["runtime_minutes"], round(14.8 * 0.65 * 0.85 / 6 * 60))
        for path in ("/", "/app.js", "/i18n.js", "/style.css", "/icon.svg", "/api/history?range=week"):
            self.assertEqual(self.get(path)[0], 200, path)
        self.assertEqual(self.get("/api/history?range=x")[0], 400)
        self.assertEqual(self.get("/../device.py")[0], 404)
        self.assertEqual(self.get("/", "HEAD"), (200, b""))
        for method in ("POST", "PUT", "DELETE"):
            self.assertEqual(self.get("/api/status", method)[0], 501)

    def test_idle_connections_do_not_block(self):
        idle = [socket.create_connection(self.server.server_address) for _ in range(10)]
        started = time.monotonic()
        self.assertEqual(self.get("/")[0], 200)
        self.assertLess(time.monotonic() - started, 2)
        for s in idle:
            s.close()


class TranslationTest(unittest.TestCase):
    def test_every_language_is_complete(self):
        static = Path(__file__).parent.parent / "pipower5_monitor" / "static"
        source = (static / "i18n.js").read_text(encoding="utf-8")
        texts = json.loads(source.split("=", 2)[-1].strip().rstrip(";"))
        for language, strings in texts.items():
            with self.subTest(language):
                self.assertEqual(list(strings), list(texts["en"]))
                for key, text in strings.items():
                    self.assertTrue(text)
                    self.assertEqual(text.count("{}"), texts["en"][key].count("{}"), key)
        used = re.findall(r"\bT\.(\w+)", (static / "app.js").read_text(encoding="utf-8"))
        used += re.findall(r'data-t="(\w+)"', (static / "index.html").read_text(encoding="utf-8"))
        self.assertLessEqual(set(used) - {"powerTitle", "batteryTitle"}, set(texts["en"]))


class DemoTest(unittest.TestCase):
    def test_readings_are_plausible(self):
        device = DemoDevice()
        readings = [device.read(T0 + i * 60) for i in range(9 * 1440)]
        self.assertTrue(all(0 < r.battery_percent <= 100 for r in readings))
        self.assertTrue(any(not r.plugged_in for r in readings))


if __name__ == "__main__":
    unittest.main()
