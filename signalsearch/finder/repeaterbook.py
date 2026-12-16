"""RepeaterBook Export API client (amateur + GMRS repeaters).

Follows RepeaterBook's API rules: approved token in X-RB-App-Token, a User-Agent
that names this app and a contact email, no redirects, back off on 429, and results
held only in memory for the session (no offline mirror). Data courtesy of RepeaterBook.com.
"""
from __future__ import annotations

import time

from .. import __version__

API = "https://www.repeaterbook.com/api/export.php"
ATTRIBUTION = "Data courtesy of RepeaterBook.com"


class RBError(Exception):
    pass


def _g(row: dict, *names, default=""):
    low = {k.lower().replace(" ", "").replace("_", ""): v for k, v in row.items()}
    for n in names:
        v = low.get(n.lower().replace(" ", "").replace("_", ""))
        if v not in (None, ""):
            return v
    return default


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _yes(v):
    return str(v).strip().lower() in ("yes", "1", "true", "y")


class RepeaterBook:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cache: dict = {}
        self.blocked_until = 0.0

    def ready(self):
        k = self.cfg["keys"]
        return bool(k.get("repeaterbook_token")) and bool(k.get("rb_contact_email"))

    def user_agent(self):
        email = self.cfg["keys"].get("rb_contact_email", "")
        return f"SignalSearch/{__version__} (+https://github.com/KB3LZV/signal-search; {email})"

    async def fetch_state(self, session, state_fips: str, gmrs: bool = False):
        if not self.ready():
            raise RBError("Add your RepeaterBook token and contact email in Settings → Data sources")
        key = (state_fips, gmrs)
        hit = self.cache.get(key)
        if hit and time.time() - hit[0] < 3600:
            return hit[1]
        if time.time() < self.blocked_until:
            raise RBError("RepeaterBook asked us to slow down; try again shortly")
        params = {"state_id": state_fips}
        if gmrs:
            params["stype"] = "gmrs"
        headers = {"X-RB-App-Token": self.cfg["keys"]["repeaterbook_token"],
                   "User-Agent": self.user_agent(), "Accept": "application/json"}
        async with session.get(API, params=params, headers=headers, allow_redirects=False, timeout=25) as r:
            if r.status == 429:
                self.blocked_until = time.time() + float(r.headers.get("Retry-After", "60") or 60)
                raise RBError("RepeaterBook rate limit (429)")
            if 300 <= r.status < 400:
                raise RBError(f"RepeaterBook redirected ({r.status}); stopped as required by its API rules")
            j = await r.json(content_type=None)
            if r.status != 200 or (isinstance(j, dict) and j.get("ok") is False):
                code = (j or {}).get("error_code", r.status) if isinstance(j, dict) else r.status
                raise RBError(f"RepeaterBook error: {code} {(j or {}).get('message', '') if isinstance(j, dict) else ''}".strip())
        rows = j.get("results") or [] if isinstance(j, dict) else []
        out = [self._norm(x, gmrs) for x in rows]
        out = [x for x in out if x]
        self.cache[key] = (time.time(), out)
        return out

    def _norm(self, r, gmrs):
        f = _f(_g(r, "Frequency"))
        if not f:
            return None
        inp = _f(_g(r, "Input Freq", "InputFreq"))
        modes = []
        if _yes(_g(r, "FM Analog", "Analog")) or gmrs:
            modes.append("FM")
        for flag, name in (("DMR", "DMR"), ("D-Star", "DSTAR"), ("System Fusion", "YSF"), ("NXDN", "NXDN"),
                           ("APCO P-25", "P25"), ("M17", "M17"), ("Tetra", "TETRA")):
            if _yes(_g(r, flag)):
                modes.append(name)
        status = _g(r, "Operational Status", "Status")
        sid, rid = _g(r, "State ID"), _g(r, "Rptr ID", "Repeater ID")
        url = f"https://www.repeaterbook.com/repeaters/details.php?state_id={sid}&ID={rid}" if sid and rid else \
            "https://www.repeaterbook.com"
        tone = _g(r, "PL", "CTCSS", "Uplink Tone")
        tsq = _g(r, "TSQ", "Downlink Tone")
        bw = _g(r, "FM Bandwidth")
        return dict(
            source="repeaterbook", service="gmrs" if gmrs else "ham",
            freq=f * 1e6, input=inp * 1e6 if inp else None,
            offset=(inp - f) * 1e6 if inp else 0.0,
            tone=str(tone) if tone not in ("", "CSQ") else "", tsq=str(tsq) if tsq not in ("", "CSQ") else "",
            modes=modes, mode=("NFM" if "FM" in modes or not modes else modes[0]),
            name=_g(r, "Callsign") or "Repeater",
            city=_g(r, "Nearest City", "City"), landmark=_g(r, "Landmark"), county=_g(r, "County"),
            state=_g(r, "State"), lat=_f(_g(r, "Lat")), lon=_f(_g(r, "Long", "Lon", "Lng")),
            use=_g(r, "Use"), status=status, color_code=_g(r, "DMR Color Code"), nac=_g(r, "P-25 NAC"),
            nodes={k: _g(r, k) for k in ("EchoLink Node", "AllStar Node", "IRLP Node", "Wires Node") if _g(r, k)},
            emcomm=[k for k in ("ARES", "RACES", "SKYWARN", "CANWARN") if _yes(_g(r, k))],
            notes=_g(r, "Notes")[:200], narrow=("12.5" in str(bw)) or ("narrow" in str(bw).lower()),
            url=url, offline=str(status).lower().startswith("off"),
            tags=["Repeater", "GMRS" if gmrs else "Amateur"], category="gmrs" if gmrs else "ham",
        )
