"""Monitors: modes that take over the radio (centre frequency and sample rate) for aircraft and ships.

  ADSB   1090 MHz, 2.4 MSPS, raw IQ -> readsb
  VDL2   136.8 MHz, 2.1 MSPS, raw IQ -> dumpvdl2
  HFDL   one HF band, 2 MSPS, raw IQ -> dumphfdl (needs an HF-capable radio such as the RSP1A)
  ACARS  around 130 MHz, every ACARS channel in the span decoded natively
  AIS    around 162 MHz, both AIS channels decoded natively

Starting a monitor remembers where the radio was; stopping it puts the radio back.
"""
from __future__ import annotations

import logging
import threading
import time

from . import decoders
from .datamodes import acars as acars_mod
from .datamodes import airband
from .datamodes.adsb import ReadsbDecoder

log = logging.getLogger("monitors")

KINDS = {
    "ADSB": dict(label="ADS-B", tool="readsb", pkg="readsb (install.sh builds it)"),
    "VDL2": dict(label="VDL2", tool="dumpvdl2", pkg="dumpvdl2 (install.sh builds it)"),
    "HFDL": dict(label="HFDL", tool="dumphfdl", pkg="dumphfdl (install.sh builds it)"),
    "ACARS": dict(label="ACARS", tool=None),
    "AIS": dict(label="AIS", tool=None),
    "STDC": dict(label="Inmarsat STD-C", tool="satdump", pkg="SatDump (install.sh builds it)"),
    "AERO": dict(label="Inmarsat Aero", tool="satdump", pkg="SatDump (install.sh builds it)"),
    "IRIDIUM": dict(label="Iridium", tool="iridium", pkg="gr-iridium + iridium-toolkit (install.sh builds them)"),
}
AERO_MODES = {"600": "AERO6", "1200": "AERO12", "10500": "AERO105"}


def tools(cfg) -> dict:
    from .datamodes import satcom
    d = cfg.get("decoders", {})
    t = {k: decoders.find_tool(k, d.get(f"{k}_path")) for k in ("readsb", "dumpvdl2", "dumphfdl")}
    s = satcom.tools()
    t["satdump"] = s["satdump"]
    t["iridium"] = s["iridium_extractor"] if s["iridium_toolkit"] else None
    return t


def best_center(freqs_hz, rate, avoid=30e3):
    """Centre covering the main (first) channel and as many others as possible, keeping every
    channel off the DC spike."""
    main = freqs_hz[0]
    usable = rate * 0.42
    best = None
    lo, hi = min(freqs_hz) - usable, max(freqs_hz) + usable
    for c in [lo + k * 25e3 for k in range(int((hi - lo) / 25e3) + 1)]:
        cover = [f for f in freqs_hz if abs(f - c) < usable]
        if not cover or any(abs(f - c) < avoid for f in cover):
            continue
        score = (main in cover, len(cover), -abs(c - (min(cover) + max(cover)) / 2))
        if best is None or score > best[0]:
            best = (score, c, cover)
    return best[1], best[2]


class MonitorManager:
    def __init__(self, engine):
        self.e = engine
        self.active = None          # dict(kind, ...)
        self.lock = threading.Lock()

    def state(self):
        a = self.active
        if not a:
            return dict(active=None)
        dec = a.get("decoder")
        if dec is None and a.get("vfo") in self.e.vfos:
            dec = self.e.vfos[a["vfo"]].decoder
        return dict(active=a["kind"], label=KINDS[a["kind"]]["label"], center=a["center"], rate=a["rate"],
                    channels=a.get("channels", []), since=a["since"], info=dict(getattr(dec, "info", {}) or {}),
                    running=bool(dec.running) if dec else True, band=a.get("band"), region=a.get("region"),
                    variant=a.get("variant"), vfo=a.get("vfo"),
                    errors=list(getattr(dec, "errors", [])[-3:]) if dec else [])

    def start(self, kind, owner=None, band=None, region=None, variant=None, freq=None):
        kind = kind.upper()
        if kind not in KINDS:
            raise ValueError(f"unknown monitor {kind}")
        e = self.e
        if not e.source:
            raise RuntimeError("No radio is running")
        if e.source.kind == "file":
            raise RuntimeError("An IQ file can't be retuned; pick a radio in Settings first")
        need = KINDS[kind]["tool"]
        t = tools(e.cfg.data)
        if need and not t[need]:
            raise RuntimeError(f"{need} is not installed on the receiver. Re-run install.sh to build it.")
        with self.lock:
            prev = self.active["prev"] if self.active else dict(center=e.source.center, rate=e.source.rate)
            self._teardown()
            lo, hi = e.source.describe().get("freq_range", [0, 6e9])
            plan = self._plan(kind, band, region, freq)
            if not lo <= plan["center"] <= hi:
                why = " HFDL needs an HF radio such as the RSP1A." if kind == "HFDL" else ""
                raise RuntimeError(f"This radio can't tune {plan['center'] / 1e6:.3f} MHz "
                                   f"({lo / 1e6:.1f}–{hi / 1e6:.0f} MHz).{why}")
            if abs(e.source.rate - plan["rate"]) > 1:
                e.device({"rate": plan["rate"]})
            e.set_center(plan["center"])
            if abs(e.source.rate - plan["rate"]) > 1 and kind in ("ADSB", "VDL2"):
                raise RuntimeError(f"The radio is running at {e.source.rate / 1e6:.3f} MSPS but "
                                   f"{KINDS[kind]['label']} needs exactly {plan['rate'] / 1e6:.1f} MSPS")
            if kind == "IRIDIUM" and e.source.rate % 250e3:
                raise RuntimeError(f"Iridium needs a sample rate that is a multiple of 250 kHz; the radio is at "
                                   f"{e.source.rate / 1e6:.3f} MSPS")
            act = dict(kind=kind, prev=prev, center=e.source.center, rate=e.source.rate, since=time.time(),
                       channels=plan.get("channels", []), band=band, region=region)
            loc = e.cfg["location"]
            rate = e.source.rate
            if kind == "ADSB":
                act["decoder"] = ReadsbDecoder(t["readsb"], e.on_aircraft, loc.get("lat"), loc.get("lon"))
            elif kind == "VDL2":
                act["decoder"] = airband.vdl2(t["dumpvdl2"], plan["center"], plan["channels"], rate,
                                              lambda m: e.on_airmsg(m))
            elif kind == "HFDL":
                act["decoder"] = airband.hfdl(t["dumphfdl"], plan["center"], plan["channels"], rate,
                                              lambda m: e.on_airmsg(m))
            elif kind == "IRIDIUM":
                from .datamodes import satcom
                st = satcom.tools()
                act["decoder"] = satcom.IridiumDecoder(st["iridium_extractor"], st["iridium_toolkit"],
                                                       e.source.center, rate, e.on_satmsg, e.on_iridium)
            if kind in ("STDC", "AERO"):
                mode = "STDC" if kind == "STDC" else AERO_MODES.get(str(variant or "600"), "AERO6")
                act["variant"] = mode
                v = e.create_vfo(plan["vfo"], mode, owner=owner)
                act["vfo"] = v.id
            elif act.get("decoder"):
                e.raw_sinks.append(act["decoder"])
            else:
                chans = plan["channels"]
                v = e.create_vfo(round(chans[0] * 1e6) if kind == "ACARS" else 161.975e6, kind, owner=owner,
                                 channels=[round(f * 1e6) for f in chans] if kind == "ACARS" else [161.975e6, 162.025e6],
                                 )
                act["vfo"] = v.id
            self.active = act
        e.emit("monitor", self.state())
        return self.state()

    def _plan(self, kind, band, region, freq=None):
        rate = self.e.source.rate
        if kind in ("STDC", "AERO"):
            from .datamodes import satcom
            f = float(freq) if freq else (satcom.STDC_CENTER if kind == "STDC" else satcom.AERO_CENTER) + 200e3
            return dict(center=f - min(300e3, rate * 0.15), rate=rate, vfo=f)
        if kind == "IRIDIUM":
            from .datamodes import satcom
            # gr-iridium needs the rate to be a multiple of 250 kHz (25 ksym/s x 10): 2.0 MSPS suits every radio
            return dict(center=satcom.IRIDIUM_CENTER, rate=2.0e6)
        if kind == "ADSB":
            return dict(center=1090e6, rate=2.4e6)
        if kind == "VDL2":
            c, ch = airband.vdl2_plan(2.1e6)
            return dict(center=c, rate=2.1e6, channels=ch)
        if kind == "HFDL":
            r = 2e6
            c, ch = airband.hfdl_plan(band or "8.9 + 10 MHz", r)
            return dict(center=c, rate=r, channels=ch)
        if kind == "ACARS":
            lst = acars_mod.CHANNELS_EU if region == "EU" else acars_mod.CHANNELS_NA
            r = max(rate, 2.4e6)
            c, cover = best_center([round(f * 1e6) for f in lst], r)
            # keep the region's order (main channel first)
            return dict(center=c, rate=r, channels=[f for f in lst if round(f * 1e6) in cover])
        if kind == "AIS":
            r = rate if rate >= 250e3 else 2.4e6
            return dict(center=162.0e6 + min(250e3, r * 0.2), rate=r, channels=[161.975, 162.025])
        raise ValueError(kind)

    def _teardown(self):
        a = self.active
        if not a:
            return
        dec = a.get("decoder")
        if dec:
            if dec in self.e.raw_sinks:
                self.e.raw_sinks.remove(dec)
            dec.stop()
        if a.get("vfo"):
            self.e.delete_vfo(a["vfo"])
        self.active = None

    def stop(self, restore=True):
        with self.lock:
            a = self.active
            if not a:
                return self.state()
            self._teardown()
            e = self.e
            if restore and e.source and e.source.kind != "file":
                p = a["prev"]
                if abs(e.source.rate - p["rate"]) > 1:
                    e.device({"rate": p["rate"]})
                e.set_center(p["center"])
        self.e.emit("monitor", self.state())
        return self.state()
