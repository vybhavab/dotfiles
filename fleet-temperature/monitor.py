#!/usr/bin/env python3
import json
import math
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import urllib.request

DB = Path(__file__).resolve().with_name("temperatures.sqlite3")


def hwmon():
    # hwmon numbering changes between boots, so match on driver name and label.
    wanted = {("coretemp", "Package id 0"): "CPU", ("nvme", "Composite"): "NVMe"}
    for chip in Path("/sys/class/hwmon").glob("hwmon*"):
        name = (chip / "name").read_text().strip()
        for label in chip.glob("temp*_label"):
            key = wanted.get((name, label.read_text().strip()))
            if key:
                try:
                    raw = label.with_name(label.name.replace("_label", "_input")).read_text()
                except OSError:
                    continue
                yield key, int(raw) / 1000


def sensors():
    if sys.platform == "darwin":
        raw = subprocess.check_output(
            ["/opt/homebrew/bin/macmon", "pipe", "-s", "1"], timeout=15
        )
        temp = json.loads(raw)["temp"]
        yield "CPU", temp["cpu_temp_avg"]
        yield "GPU", temp["gpu_temp_avg"]
    else:
        for zone in Path("/sys/class/thermal").glob("thermal_zone*"):
            if (zone / "type").read_text().strip() == "cpu-thermal":
                yield "cpu-thermal", int((zone / "temp").read_text()) / 1000
        yield from hwmon()


def record(db, now, readings):
    rows = [(now, name, value) for name, value in readings
            if value is not None and math.isfinite(value) and 0 < value < 150]
    if not rows:
        raise RuntimeError("No valid temperature readings")
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS samples (ts INTEGER, sensor TEXT, c REAL)")
        db.execute("CREATE INDEX IF NOT EXISTS by_time ON samples(ts)")
        db.executemany("INSERT INTO samples VALUES (?, ?, ?)", rows)
        db.execute("DELETE FROM samples WHERE ts < ?", (now - 30 * 86400,))


def report(db, now):
    rows = db.execute("""
        SELECT sensor, c, ts, peak FROM (
          SELECT *, max(c) OVER (PARTITION BY sensor) AS peak,
                 row_number() OVER (PARTITION BY sensor ORDER BY ts DESC) AS rank
          FROM samples WHERE ts >= ?
        ) WHERE rank = 1 ORDER BY sensor
    """, (now - 86400,)).fetchall()
    if not rows:
        raise SystemExit("No readings in 24h")
    stale = False
    for name, value, ts, peak in rows:
        age = now - ts
        stale |= age > 180
        print(f"{name} {value:.1f}°C   24h peak {peak:.1f}°C   {age}s ago"
              + ("   STALE" if age > 180 else ""))
    return int(stale)


if __name__ == "__main__":
    if sys.argv[1:] == ["sample"]:
        values = dict(sensors())
        record(sqlite3.connect(DB), int(time.time()), values.items())
        endpoint = DB.with_name("webhook")
        if endpoint.exists():
            payload = {("cpu" if k == "cpu-thermal" else k.lower()): v for k, v in values.items()
                       if v is not None and math.isfinite(v) and 0 < v < 150}
            req = urllib.request.Request(endpoint.read_text().strip(),
                                         data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=8):
                pass
    elif sys.argv[1:] == ["status"]:
        sys.exit(report(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True), int(time.time())))
    else:
        sys.exit("Usage: monitor.py sample|status")
