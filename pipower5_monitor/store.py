"""History in a single SQLite file: one row per minute, plus outages and supply dips."""

import os
import sqlite3
import time
from contextlib import closing

SCHEMA = """
CREATE TABLE IF NOT EXISTS minutes (
    ts          INTEGER PRIMARY KEY,  -- start of the minute, unix time
    n           INTEGER NOT NULL,     -- readings averaged into this row
    battery     REAL NOT NULL,        -- percent
    battery_v   REAL NOT NULL,
    input_w     REAL NOT NULL,
    output_w    REAL NOT NULL,
    output_max  REAL NOT NULL,
    input_wh    REAL NOT NULL,
    output_wh   REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS outages (
    id            INTEGER PRIMARY KEY,
    start         INTEGER NOT NULL,   -- unix time, with decimals since version 1.1
    end           INTEGER,            -- NULL while the outage is in progress
    battery_start INTEGER NOT NULL,
    battery_end   INTEGER NOT NULL,
    output_wh     REAL NOT NULL DEFAULT 0,
    approximate   INTEGER NOT NULL DEFAULT 0  -- the monitor was off when power returned
);
CREATE INDEX IF NOT EXISTS outages_start ON outages (start);
CREATE TABLE IF NOT EXISTS dips (
    id       INTEGER PRIMARY KEY,
    start    REAL NOT NULL,
    end      REAL NOT NULL,
    lowest_v REAL NOT NULL,
    normal_v REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS dips_start ON dips (start);
PRAGMA user_version = 2;
"""

RANGES = {"day": 86400, "week": 7 * 86400, "month": 30 * 86400, "year": 365 * 86400}
BUCKETS = (60, 300, 900, 1800, 3600, 7200, 14400, 43200, 86400)
MAX_POINTS = 400
MAX_DIPS = 100  # listed one by one; the totals always count them all
SHORT_OUTAGE = 10  # seconds


class Store:
    def __init__(self, path):
        self.path = path
        folder = os.path.dirname(os.path.abspath(path))
        os.makedirs(folder, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode = WAL")
        # FULL: what is committed survives a sudden power loss. This is a UPS log.
        self.db.execute("PRAGMA synchronous = FULL")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    # --- writing (sampler thread only) ---

    def add_minute(self, ts, n, battery, battery_v, input_w, output_w, output_max, input_wh, output_wh):
        with self.db:
            self.db.execute(
                """INSERT INTO minutes VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT (ts) DO UPDATE SET
                    battery   = (battery   * n + excluded.battery   * excluded.n) / (n + excluded.n),
                    battery_v = (battery_v * n + excluded.battery_v * excluded.n) / (n + excluded.n),
                    input_w   = (input_w   * n + excluded.input_w   * excluded.n) / (n + excluded.n),
                    output_w  = (output_w  * n + excluded.output_w  * excluded.n) / (n + excluded.n),
                    output_max = max(output_max, excluded.output_max),
                    input_wh  = input_wh  + excluded.input_wh,
                    output_wh = output_wh + excluded.output_wh,
                    n = n + excluded.n""",
                (ts, n, battery, battery_v, input_w, output_w, output_max, input_wh, output_wh),
            )

    def open_outage(self):
        """The outage left in progress by a previous run, or None."""
        row = self.db.execute(
            """SELECT id, start, battery_start, battery_end, output_wh FROM outages
            WHERE end IS NULL ORDER BY id DESC LIMIT 1"""
        ).fetchone()
        return row and {**dict(zip(("id", "start", "battery_start", "battery", "wh"), row)),
                        "end": None, "approximate": False, "ours": False}

    def start_outage(self, ts, battery):
        with self.db:
            return self.db.execute(
                "INSERT INTO outages (start, battery_start, battery_end) VALUES (?,?,?)",
                (round(ts, 1), battery, battery),
            ).lastrowid

    def update_outage(self, outage_id, battery, output_wh, end=None, approximate=False, start=None):
        with self.db:
            self.db.execute(
                "UPDATE outages SET battery_end=?, output_wh=?, end=?, approximate=?, start=coalesce(?, start) WHERE id=?",
                (battery, output_wh, None if end is None else round(end, 1), int(approximate),
                 None if start is None else round(start, 1), outage_id),
            )

    def add_dip(self, start, end, lowest_v, normal_v):
        with self.db:
            self.db.execute(
                "INSERT INTO dips (start, end, lowest_v, normal_v) VALUES (?,?,?,?)",
                (round(start, 1), round(end, 1), round(lowest_v, 3), round(normal_v, 3)),
            )

    def prune(self, days, now=None):
        if days > 0:
            limit = int((time.time() if now is None else now) - days * 86400)
            with self.db:
                self.db.execute("DELETE FROM minutes WHERE ts < ?", (limit,))
                self.db.execute("DELETE FROM outages WHERE end < ?", (limit,))
                self.db.execute("DELETE FROM dips WHERE end < ?", (limit,))

    # --- reading (one short-lived connection per call, safe from any thread) ---

    def _reader(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("PRAGMA query_only = 1")
        db.row_factory = sqlite3.Row
        return closing(db)

    @staticmethod
    def _months(db, now):
        """Outages and dips per calendar month (local time), last 12 months, newest first."""
        first = db.execute(
            "SELECT min(t) FROM (SELECT min(ts) t FROM minutes UNION ALL SELECT min(start) FROM outages)"
        ).fetchone()[0]
        if first is None:
            return []
        year, month = time.localtime(now)[:2]
        months = {}
        for _ in range(12):
            months[f"{year}-{month:02d}"] = {
                "outages": 0, "short": 0, "outage_seconds": 0, "longest_seconds": 0, "dips": 0}
            start = time.mktime((year, month, 1, 0, 0, 0, 0, 0, -1))
            if start <= first:
                break
            year, month = (year, month - 1) if month > 1 else (year - 1, 12)

        def key(ts):
            return time.strftime("%Y-%m", time.localtime(ts))

        for row in db.execute("SELECT start, end FROM outages WHERE start >= ? AND start <= ?", (start, now)):
            entry, seconds = months[key(row["start"])], (row["end"] or now) - row["start"]
            entry["outages"] += 1
            entry["short"] += seconds < SHORT_OUTAGE and row["end"] is not None
            entry["outage_seconds"] = round(entry["outage_seconds"] + seconds, 1)
            entry["longest_seconds"] = max(entry["longest_seconds"], round(seconds, 1))
        for row in db.execute("SELECT start FROM dips WHERE start >= ? AND start <= ?", (start, now)):
            months[key(row["start"])]["dips"] += 1
        return [{"month": name, **entry} for name, entry in months.items()]

    @staticmethod
    def _edges(start, now, bucket):
        """Where the intervals begin. Days begin at local midnight, also when daylight saving time changes."""
        if bucket < 86400:
            offset = time.localtime(now).tm_gmtoff
            return range((start + offset) // bucket * bucket - offset, now + 1, bucket)
        year, month, day = time.localtime(start)[:3]
        days = (int(time.mktime((year, month, day + i, 0, 0, 0, 0, 0, -1))) for i in range((now - start) // 86400 + 3))
        return [ts for ts in days if ts <= now]

    def history(self, range_name, now=None):
        now = int(time.time() if now is None else now)
        start = now - RANGES[range_name]
        with self._reader() as db:
            first = db.execute("SELECT min(ts) FROM minutes WHERE ts >= ?", (start,)).fetchone()[0]
            if first is not None:
                start = max(start, first)
            span = now - start
            bucket = next((b for b in BUCKETS if span / b <= MAX_POINTS), BUCKETS[-1])
            edges = [*self._edges(start, now, bucket), now + 1]
            points, total, peak = [], [0] * 4, None
            for left, right in zip(edges, edges[1:]):
                # One indexed lookup per interval: much faster than GROUP BY, which has to sort every row.
                lowest, highest, *sums = db.execute(
                    """SELECT min(battery), max(output_max), sum(n), sum(battery * n), sum(input_w * n),
                        sum(output_w * n), sum(input_wh), sum(output_wh)
                    FROM minutes WHERE ts >= ? AND ts < ?""",
                    (max(left, start), right),
                ).fetchone()
                n, battery, input_w, output_w, input_wh, output_wh = sums
                if n:
                    points.append((left, battery / n, lowest, input_w / n, output_w / n, highest))
                    total = [a + b for a, b in zip(total, (n, output_w, input_wh, output_wh))]
                    peak = highest if peak is None else max(peak, highest)
            outages = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM outages WHERE coalesce(end, ?) >= ? AND start <= ? ORDER BY start DESC",
                    (now, start, now),
                )
            ]
            dip_total = db.execute(
                "SELECT count(*), min(lowest_v) FROM dips WHERE end >= ? AND start <= ?", (start, now)
            ).fetchone()
            dips = [
                dict(row)
                for row in db.execute(
                    """SELECT start, end, lowest_v, normal_v FROM dips
                    WHERE end >= ? AND start <= ? ORDER BY start DESC LIMIT ?""",
                    (start, now, MAX_DIPS),
                )
            ]
            months = self._months(db, now)

        def r(value, digits=2):
            return None if value is None else round(value, digits)

        for outage in outages:
            outage["approximate"] = bool(outage["approximate"])
            outage["output_wh"] = r(outage["output_wh"])
        return {
            "range": range_name,
            "start": start,
            "end": now,
            "bucket": bucket,
            "columns": ["ts", "battery", "battery_min", "input_w", "output_w", "output_max"],
            "points": [[row[0], *(r(v) for v in row[1:])] for row in points],
            "summary": {
                "input_wh": r(total[2]) if points else None,
                "output_wh": r(total[3]) if points else None,
                "output_avg_w": r(total[1] / total[0]) if points else None,
                "output_max_w": r(peak),
                "outages": len(outages),
                "outage_seconds": round(sum(
                    min(o["end"] or now, now) - max(o["start"], start) for o in outages
                ), 1),
                "dips": dip_total[0],
                "dip_lowest_v": r(dip_total[1]),
            },
            "outages": outages,
            "dips": dips,
            "months": months,
        }
