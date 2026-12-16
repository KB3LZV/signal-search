"""EiBi shortwave broadcast schedule and gpsd location."""
from __future__ import annotations

import asyncio
import csv
import datetime as dt
import io
import json
import logging
import os
import time

log = logging.getLogger("extras")


def _last_sunday(year, month):
    d = dt.date(year, month + 1, 1) - dt.timedelta(days=1) if month < 12 else dt.date(year, 12, 31)
    return d - dt.timedelta(days=(d.weekday() + 1) % 7)


def eibi_season(today: dt.date | None = None):
    t = today or dt.datetime.utcnow().date()
    a_start, b_start = _last_sunday(t.year, 3), _last_sunday(t.year, 10)
    if a_start <= t < b_start:
        return f"a{t.year % 100:02d}"
    year = t.year if t >= b_start else t.year - 1
    return f"b{year % 100:02d}"


class EiBi:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.rows = []
        self.season = None
        self.loaded_at = 0

    def _path(self, season):
        return os.path.join(self.data_dir, f"sked-{season}.csv")

    async def load(self, session=None, force=False):
        season = eibi_season()
        path = self._path(season)
        if (force or not os.path.exists(path)) and session is not None:
            for s in (season, ("a" if season[0] == "b" else "b") + season[1:]):
                url = f"http://www.eibispace.de/dx/sked-{s}.csv"
                try:
                    async with session.get(url, timeout=30) as r:
                        if r.status == 200:
                            data = await r.read()
                            with open(self._path(s), "wb") as f:
                                f.write(data)
                            season, path = s, self._path(s)
                            break
                except Exception as e:
                    log.warning("eibi download: %s", e)
        if not os.path.exists(path):
            cands = sorted(p for p in os.listdir(self.data_dir) if p.startswith("sked-"))
            if not cands:
                return False
            path = os.path.join(self.data_dir, cands[-1])
        raw = open(path, "rb").read().decode("latin-1")
        rows = []
        for r in csv.reader(io.StringIO(raw), delimiter=";"):
            if len(r) < 7 or not r[0].replace(".", "").isdigit():
                continue
            try:
                khz = float(r[0])
                t0, _, t1 = r[1].partition("-")
                rows.append(dict(khz=khz, start=int(t0), end=int(t1 or t0), days=r[2], itu=r[3],
                                 station=r[4], lang=r[5], target=r[6], remarks=r[7] if len(r) > 7 else ""))
            except ValueError:
                continue
        self.rows, self.season, self.loaded_at = rows, os.path.basename(path)[5:8], time.time()
        return True

    def on_air(self, now: dt.datetime | None = None, lo_khz=0, hi_khz=1e9):
        now = now or dt.datetime.utcnow()
        hhmm = now.hour * 100 + now.minute
        dow = str(now.isoweekday())  # EiBi: 1=Mon..7=Sun
        out = []
        for r in self.rows:
            if not (lo_khz <= r["khz"] <= hi_khz):
                continue
            s, e = r["start"], r["end"]
            live = (s <= hhmm < e) if s < e else (hhmm >= s or hhmm < e) if s != e else True
            if live and r["days"] and r["days"][0].isdigit() and dow not in r["days"]:
                live = False
            if live:
                out.append(r)
        return out


class GPSD:
    """Minimal gpsd client: updates the station location from a USB GPS."""

    def __init__(self, host, port, on_fix):
        self.host, self.port, self.on_fix = host, port, on_fix
        self.task = None
        self.last = None

    def start(self):
        if not self.task:
            self.task = asyncio.ensure_future(self._run())

    def stop(self):
        if self.task:
            self.task.cancel()
            self.task = None

    async def _run(self):
        while True:
            try:
                r, w = await asyncio.open_connection(self.host, self.port)
                w.write(b'?WATCH={"enable":true,"json":true}\n')
                await w.drain()
                last_push = 0
                while True:
                    line = await r.readline()
                    if not line:
                        break
                    try:
                        j = json.loads(line)
                    except ValueError:
                        continue
                    if j.get("class") == "TPV" and j.get("mode", 0) >= 2 and "lat" in j:
                        self.last = dict(lat=j["lat"], lon=j["lon"], alt=j.get("alt"), mode=j["mode"],
                                         time=j.get("time"))
                        if time.time() - last_push > 10:
                            last_push = time.time()
                            await self.on_fix(self.last)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.info("gpsd: %s", e)
            await asyncio.sleep(10)
