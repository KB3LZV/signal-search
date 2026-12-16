"""Frequency Finder: merges RepeaterBook, RadioReference and built-in reference
channels around the station location, sorted by distance."""
from __future__ import annotations

import asyncio
import json
import logging
import os

from .geo import areas_near, bearing_deg, compass, distance_km
from .radioreference import RadioReference, RRError
from .repeaterbook import ATTRIBUTION, RBError, RepeaterBook

log = logging.getLogger("finder")
DATA = os.path.join(os.path.dirname(__file__), "..", "data")


def load_builtin():
    with open(os.path.join(DATA, "channels.json")) as f:
        return json.load(f)["channels"]


class Finder:
    def __init__(self, cfg):
        self.cfg = cfg
        self.rb = RepeaterBook(cfg)
        self.rr = RadioReference(cfg)
        self.builtin = load_builtin()

    def status(self):
        return dict(repeaterbook=self.rb.ready(), radioreference=self.rr.ready(), attribution=ATTRIBUTION)

    async def search(self, session, lat, lon, radius_km=60, sources=("rb", "gmrs", "rr", "builtin")):
        results, notes, area = [], [], None
        need_area = ("rb" in sources or "gmrs" in sources or "rr" in sources) and lat is not None
        areas = []
        if need_area:
            try:
                area, areas = await areas_near(session, lat, lon, radius_km)
            except Exception as e:
                notes.append(f"Location lookup failed (offline?): {e}")
        states = sorted({a["state_fips"] for a in areas if a and a.get("state_fips")})

        async def rb(gmrs):
            out = []
            for s in states[:6]:
                try:
                    out += await self.rb.fetch_state(session, s, gmrs=gmrs)
                except RBError as e:
                    notes.append(str(e))
                    break
                except Exception as e:
                    notes.append(f"RepeaterBook: {e}")
                    break
            return out

        async def rr():
            out, systems = [], []
            for a in areas[:8]:
                try:
                    r = await self.rr.county_freqs(session, a["state_code"], a["county"])
                    out += r["freqs"]
                    systems += [dict(s, county=r["county"]) for s in r["systems"]]
                except RRError as e:
                    notes.append(str(e))
                    break
                except Exception as e:
                    notes.append(f"RadioReference: {e}")
                    break
            return out, systems

        tasks = {}
        if "rb" in sources and states:
            tasks["rb"] = rb(False)
        if "gmrs" in sources and states:
            tasks["gmrs"] = rb(True)
        if "rr" in sources and areas:
            tasks["rr"] = rr()
        done = dict(zip(tasks, await asyncio.gather(*tasks.values()))) if tasks else {}
        systems = []
        for k, v in done.items():
            if k == "rr":
                results += v[0]
                systems = v[1]
            else:
                results += v
        if "builtin" in sources:
            results += [dict(b) for b in self.builtin]
        # distance / bearing, radius filter (entries without coordinates are kept, unsorted at the end)
        keep = []
        seen = set()
        for r in results:
            if r.get("lat") is not None and r.get("lon") is not None and lat is not None:
                d = distance_km(lat, lon, r["lat"], r["lon"])
                r["dist_km"] = round(d, 1)
                b = bearing_deg(lat, lon, r["lat"], r["lon"])
                r["bearing"] = round(b)
                r["compass"] = compass(b)
                if d > radius_km and r["source"] != "radioreference":
                    continue
            key = (r["source"], round(r["freq"]), r.get("name"), r.get("tone"))
            if key in seen:
                continue
            seen.add(key)
            keep.append(r)
        keep.sort(key=lambda r: (r.get("dist_km") is None, r.get("dist_km") or 0, r["freq"]))
        notes = list(dict.fromkeys(notes))
        return dict(results=keep, systems=systems, area=area, counties=[a["county"] for a in areas],
                    notes=notes, attribution=ATTRIBUTION if any(r["source"] == "repeaterbook" for r in keep) else "")
