"""Location helpers: distance/bearing, Maidenhead grid, and county lookup via the free
FCC Area API (used to decide which states/counties to query)."""
from __future__ import annotations

import asyncio
import math

R_EARTH = 6371.0088


def distance_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R_EARTH * math.asin(min(1, math.sqrt(a)))


def bearing_deg(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def destination(lat, lon, bearing, km):
    d = km / R_EARTH
    b = math.radians(bearing)
    p1, l1 = math.radians(lat), math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180


def compass(b):
    return ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"][
        int((b + 11.25) // 22.5) % 16]


def to_grid(lat, lon, precision=6):
    lon += 180
    lat += 90
    g = chr(65 + int(lon // 20)) + chr(65 + int(lat // 10))
    lon %= 20
    lat %= 10
    g += str(int(lon // 2)) + str(int(lat // 1))
    if precision >= 6:
        lon %= 2
        lat %= 1
        g += chr(97 + int(lon * 12)) + chr(97 + int(lat * 24))
    return g


def from_grid(grid: str):
    g = grid.strip()
    if len(g) < 4:
        raise ValueError("grid square needs at least 4 characters")
    lon = (ord(g[0].upper()) - 65) * 20 - 180
    lat = (ord(g[1].upper()) - 65) * 10 - 90
    lon += int(g[2]) * 2
    lat += int(g[3])
    if len(g) >= 6:
        lon += (ord(g[4].lower()) - 97) / 12 + 1 / 24
        lat += (ord(g[5].lower()) - 97) / 24 + 1 / 48
    else:
        lon += 1
        lat += 0.5
    return lat, lon


async def fcc_area(session, lat, lon):
    url = "https://geo.fcc.gov/api/census/area"
    async with session.get(url, params=dict(lat=f"{lat:.5f}", lon=f"{lon:.5f}", format="json"),
                           timeout=10) as r:
        j = await r.json(content_type=None)
    res = (j or {}).get("results") or []
    if not res:
        return None
    r0 = res[0]
    return dict(county=r0.get("county_name"), county_fips=r0.get("county_fips"),
                state=r0.get("state_name"), state_code=r0.get("state_code"), state_fips=r0.get("state_fips"))


_area_cache: dict = {}


async def areas_near(session, lat, lon, radius_km):
    """Counties/states touched by the search circle (centre + 8 points on the rim + 8 halfway)."""
    pts = [(lat, lon)]
    for b in range(0, 360, 45):
        pts.append(destination(lat, lon, b, radius_km * 0.5))
        pts.append(destination(lat, lon, b, radius_km * 0.95))

    async def one(p):
        key = (round(p[0], 2), round(p[1], 2))
        if key not in _area_cache:
            try:
                _area_cache[key] = await fcc_area(session, *p)
            except Exception:
                _area_cache[key] = None
        return _area_cache[key]

    res = await asyncio.gather(*(one(p) for p in pts))
    home = res[0]
    seen, out = set(), []
    for r in res:
        if r and r["county_fips"] not in seen:
            seen.add(r["county_fips"])
            out.append(r)
    return home, out
