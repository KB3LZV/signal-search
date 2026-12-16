"""RadioReference.com database (SOAP) client: county conventional frequencies such as
fire/EMS dispatch, plus the names of trunked systems. Needs a RadioReference Premium
subscription and an application key (request one at https://www.radioreference.com/account/api).
Results are kept in memory for the session only."""
from __future__ import annotations

import asyncio
import re
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

ENDPOINT = "https://api.radioreference.com/soap2/index.php"
NS = "http://api.radioreference.com/soap2"


class RRError(Exception):
    pass


def _to_py(el):
    kids = list(el)
    if not kids:
        return (el.text or "").strip()
    if all(k.tag.split("}")[-1] == "item" for k in kids):
        return [_to_py(k) for k in kids]
    return {k.tag.split("}")[-1]: _to_py(k) for k in kids}


CATEGORY_RULES = [
    ("fire", re.compile(r"fire|rescue|ems|ambulance|medic|hospital|med ?evac", re.I)),
    ("law", re.compile(r"law|police|sheriff|trooper|state police|corrections|jail|marshal", re.I)),
    ("interop", re.compile(r"interop|mutual aid|tac|vcall|vtac|utac|ucall|8tac|8call", re.I)),
    ("emgmt", re.compile(r"emergency management|oem|ema\b|cert|skywarn|ares|races|hazmat", re.I)),
    ("pubworks", re.compile(r"public works|highway|road|utilit|water|sewer|transport|transit|dot\b", re.I)),
    ("aviation", re.compile(r"airport|aviation|tower|ctaf|unicom|atis", re.I)),
    ("marine", re.compile(r"marine|harbor|port|coast guard|natural resources|dnr", re.I)),
    ("schools", re.compile(r"school|university|college|campus", re.I)),
    ("business", re.compile(r"business|security|mall|hotel|industrial|retail", re.I)),
]

MODE_MAP = {"fm": "NFM", "fmn": "NFM", "fmw": "WFM", "am": "AM", "dmr": "DMR", "p25": "P25",
            "apco-25": "P25", "nxdn": "NXDN", "d-star": "DSTAR", "dstar": "DSTAR", "ysf": "YSF",
            "fusion": "YSF", "usb": "USB", "lsb": "LSB", "cw": "CW", "telm": "NFM"}


def classify(*texts):
    t = " ".join(x for x in texts if x)
    for name, rx in CATEGORY_RULES:
        if rx.search(t):
            return name
    return "other"


class RadioReference:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cache: dict = {}
        self.modes: dict = {}

    def ready(self):
        k = self.cfg["keys"]
        return all(k.get(x) for x in ("rr_username", "rr_password", "rr_appkey"))

    def _auth(self):
        k = self.cfg["keys"]
        return ("<authInfo>" + "".join(f"<{n}>{escape(str(v))}</{n}>" for n, v in (
            ("username", k["rr_username"]), ("password", k["rr_password"]), ("appKey", k["rr_appkey"]),
            ("version", "latest"), ("style", "doc"))) + "</authInfo>")

    async def call(self, session, method, **params):
        if not self.ready():
            raise RRError("Add your RadioReference username, password and app key in Settings → Data sources")
        key = (method, tuple(sorted(params.items())))
        hit = self.cache.get(key)
        if hit and time.time() - hit[0] < 6 * 3600:
            return hit[1]
        body = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in params.items()) + self._auth()
        env = ('<?xml version="1.0" encoding="UTF-8"?><SOAP-ENV:Envelope '
               'xmlns:SOAP-ENV="http://schemas.xmlsoap.org/soap/envelope/" '
               f'xmlns:ns1="{NS}"><SOAP-ENV:Body><ns1:{method}>{body}</ns1:{method}>'
               '</SOAP-ENV:Body></SOAP-ENV:Envelope>')
        headers = {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{NS}#{method}"'}
        async with session.post(ENDPOINT, data=env.encode(), headers=headers, timeout=30) as r:
            text = await r.read()
        root = ET.fromstring(text)
        body_el = root.find("{http://schemas.xmlsoap.org/soap/envelope/}Body")
        fault = body_el.find("{http://schemas.xmlsoap.org/soap/envelope/}Fault")
        if fault is not None:
            raise RRError("RadioReference: " + (fault.findtext("faultstring") or "error"))
        resp = list(body_el)[0]
        ret = resp.find("return") if resp.find("return") is not None else resp.find(f"{{{NS}}}return")
        val = _to_py(ret) if ret is not None else None
        self.cache[key] = (time.time(), val)
        return val

    async def _ctid(self, session, state_code, county_name):
        country = await self.call(session, "getCountryInfo", coid=1)
        states = country.get("stateList") or []
        st = next((s for s in states if str(s.get("stateCode", "")).upper() == state_code.upper()), None)
        if not st:
            return None, None
        info = await self.call(session, "getStateInfo", stid=st["stid"])
        want = re.sub(r"\s+(county|parish|borough|census area|municipality|city and borough)$", "",
                      county_name or "", flags=re.I).strip().lower()
        for c in info.get("countyList") or []:
            name = str(c.get("countyName", "")).strip().lower()
            if name == want or name.replace(" city", "") == want.replace(" city", ""):
                return int(c["ctid"]), info
        return None, info

    async def _mode_name(self, session, mid):
        if not mid or mid in self.modes:
            return self.modes.get(mid, "")
        try:
            r = await self.call(session, "getMode", mode=int(mid))
            item = r[0] if isinstance(r, list) and r else r
            self.modes[mid] = (item or {}).get("modeName", "")
        except Exception:
            self.modes[mid] = ""
        return self.modes[mid]

    async def county_freqs(self, session, state_code, county_name, max_subcats=80):
        ctid, _ = await self._ctid(session, state_code, county_name)
        if not ctid:
            return dict(county=county_name, freqs=[], systems=[])
        ci = await self.call(session, "getCountyInfo", ctid=ctid)
        cname = ci.get("countyName", county_name)
        lat0, lon0 = _num(ci.get("lat")), _num(ci.get("lon"))
        jobs = []
        for cat in ci.get("cats") or []:
            for sc in cat.get("subcats") or []:
                jobs.append((cat.get("cName", ""), sc))
        jobs = jobs[:max_subcats]
        sem = asyncio.Semaphore(4)

        async def one(cat_name, sc):
            async with sem:
                try:
                    return cat_name, sc, await self.call(session, "getSubcatFreqs", scid=sc["scid"])
                except RRError:
                    return cat_name, sc, []

        results = await asyncio.gather(*(one(c, s) for c, s in jobs))
        freqs = []
        for cat_name, sc, fl in results:
            for f in fl or []:
                out = _num(f.get("out"))
                if not out:
                    continue
                tags = [t.get("tagDescr", "") for t in (f.get("tags") or []) if isinstance(t, dict)]
                mname = await self._mode_name(session, f.get("mode"))
                mode = MODE_MAP.get(mname.strip().lower(), "NFM")
                inp = _num(f.get("in"))
                freqs.append(dict(
                    source="radioreference", service="public", freq=out * 1e6,
                    input=inp * 1e6 if inp else None, offset=(inp - out) * 1e6 if inp else 0.0,
                    tone=str(f.get("tone") or ""), name=f.get("alpha") or f.get("descr") or "",
                    descr=f.get("descr") or "", agency=f"{cat_name} / {sc.get('scName', '')}".strip(" /"),
                    county=cname, mode=mode, mode_name=mname, modes=[mname] if mname else [],
                    enc=str(f.get("enc", "0")) not in ("0", ""), tags=tags,
                    color_code=f.get("colorCode", ""), nac="",
                    lat=_num(sc.get("lat")) or lat0, lon=_num(sc.get("lon")) or lon0,
                    category=classify(" ".join(tags), cat_name, sc.get("scName", ""), f.get("descr", "")),
                    url=f"https://www.radioreference.com/db/browse/ctid/{ctid}",
                ))
        systems = []
        for t in ci.get("trsList") or []:
            systems.append(dict(name=t.get("sName"), sid=t.get("sid"),
                                url=f"https://www.radioreference.com/db/sid/{t.get('sid')}"))
        return dict(county=cname, freqs=freqs, systems=systems)


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None
