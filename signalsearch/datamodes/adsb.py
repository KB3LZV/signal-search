"""ADS-B / Mode S on 1090 MHz.

The radio is parked on 1090 MHz at 2.4 MSPS and its raw IQ is piped (16-bit signed) into readsb
(wiedehopf's dump1090 successor), which demodulates Mode S, checks CRCs, decodes CPR positions and
keeps the aircraft table. readsb writes aircraft.json once a second; we read it and pass the aircraft
on to the browser map.

The encoder at the bottom makes real DF17 extended squitters (identification, airborne position,
velocity) for the self-tests.
"""
from __future__ import annotations

import json
import logging
import math
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time

import numpy as np

log = logging.getLogger("adsb")

RATE = 2.4e6
CENTER = 1090e6


class ReadsbDecoder:
    def __init__(self, exe, on_aircraft, lat=None, lon=None):
        self.on_aircraft = on_aircraft
        self.tmp = tempfile.mkdtemp(prefix="ss-adsb-")
        args = [exe, "--device-type", "ifile", "--ifile", "-", "--iformat", "SC16",
                "--write-json", self.tmp, "--write-json-every", "1", "--json-location-accuracy", "2"]
        if lat is not None and lon is not None:
            args += ["--lat", f"{lat:.4f}", "--lon", f"{lon:.4f}"]
        log.info("starting %s", " ".join(args))
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, cwd=self.tmp, creationflags=flags)
        self.running = True
        self.q = queue.Queue(maxsize=48)
        self.info = dict(aircraft=0, messages=0, with_pos=0)
        self.tracks: dict[str, list] = {}
        threading.Thread(target=self._writer, daemon=True).start()
        threading.Thread(target=self._poll, daemon=True).start()

    def feed(self, x: np.ndarray):
        """Raw wideband IQ from the radio (complex64, full scale +-1)."""
        if not self.running:
            return
        s = np.empty(2 * len(x), np.int16)
        s[0::2] = np.clip(x.real * 32767, -32767, 32767)
        s[1::2] = np.clip(x.imag * 32767, -32767, 32767)
        try:
            self.q.put_nowait(s.tobytes())
        except queue.Full:
            pass

    def _writer(self):
        while self.running:
            try:
                b = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.proc.stdin.write(b)
            except (BrokenPipeError, OSError, ValueError):
                self.running = False

    def _poll(self):
        path = os.path.join(self.tmp, "aircraft.json")
        last = 0.0
        while self.running:
            time.sleep(1.0)
            try:
                st = os.stat(path)
                if st.st_mtime == last:
                    continue
                last = st.st_mtime
                with open(path) as f:
                    d = json.load(f)
            except (OSError, ValueError):
                continue
            self.on_aircraft(self.convert(d))

    def convert(self, d):
        now = time.time()
        out = []
        for a in d.get("aircraft", []):
            hexid = a.get("hex", "").lstrip("~")
            if not hexid:
                continue
            seen = a.get("seen", 999)
            if seen > 120:
                continue
            ac = dict(hex=hexid, flight=(a.get("flight") or "").strip(), squawk=a.get("squawk"),
                      alt=a.get("alt_baro") if a.get("alt_baro") != "ground" else 0,
                      ground=a.get("alt_baro") == "ground", gs=a.get("gs"), track=a.get("track"),
                      vrate=a.get("baro_rate"), category=a.get("category"), rssi=a.get("rssi"),
                      seen=seen, msgs=a.get("messages"), emergency=a.get("emergency"), src="adsb",
                      reg=a.get("r"), type=a.get("t"))
            if a.get("lat") is not None and a.get("seen_pos", 999) < 60:
                ac["lat"], ac["lon"] = round(a["lat"], 5), round(a["lon"], 5)
                tr = self.tracks.setdefault(hexid, [])
                if not tr or abs(tr[-1][0] - ac["lat"]) + abs(tr[-1][1] - ac["lon"]) > 1e-4:
                    tr.append([ac["lat"], ac["lon"], ac.get("alt") or 0, round(now)])
                    del tr[:-120]
                ac["trail"] = tr
            out.append(ac)
        self.info.update(aircraft=len(out), with_pos=sum(1 for a in out if "lat" in a),
                         messages=d.get("messages", 0))
        for h in [h for h in self.tracks if h not in {a["hex"] for a in out}]:
            if now - self.tracks[h][-1][3] > 600:
                del self.tracks[h]
        return out

    def stop(self):
        self.running = False
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.terminate()
            self.proc.wait(3)
        except Exception:
            self.proc.kill()
        shutil.rmtree(self.tmp, ignore_errors=True)


# ------------------------------------------------------------------ test signal generator
GEN = 0xFFF409
CHARS = "#ABCDEFGHIJKLMNOPQRSTUVWXYZ##### ###############0123456789######"


def crc24(bits_int: int, nbits: int) -> int:
    """Mode S parity over the first nbits-24 bits (remainder after polynomial division)."""
    data = bits_int >> 24
    n = nbits - 24
    reg = data << 24
    for i in range(n + 23, 23, -1):
        if reg & (1 << i):
            reg ^= (0x1FFF409 << (i - 24))
    return reg & 0xFFFFFF


def _df17(icao: int, me: int) -> str:
    msg = (17 << 107) | (5 << 104) | (icao << 80) | (me << 24)
    msg |= crc24(msg, 112)
    return f"{msg:028X}"


def ident(icao: int, callsign: str, cat=3) -> str:
    cs = callsign.upper().ljust(8)[:8]
    v = (4 << 51) | (cat << 48)
    for i, c in enumerate(cs):
        v |= CHARS.index(c) << (42 - 6 * i)
    return _df17(icao, v)


def _nl(lat):
    if abs(lat) >= 87:
        return 1
    a = 1 - math.cos(math.pi / (2 * 15))
    b = math.cos(math.pi / 180 * abs(lat)) ** 2
    return int(math.floor(2 * math.pi / math.acos(1 - a / b)))


def position(icao: int, lat: float, lon: float, alt_ft: int, odd: bool) -> str:
    i = 1 if odd else 0
    dlat = 360.0 / (60 - i)
    yz = int(math.floor(131072 * (lat % dlat) / dlat + 0.5))
    rlat = dlat * (yz / 131072 + math.floor(lat / dlat))
    nl = _nl(rlat) - i
    dlon = 360.0 / nl if nl > 0 else 360.0
    xz = int(math.floor(131072 * (lon % dlon) / dlon + 0.5))
    yz &= 0x1FFFF
    xz &= 0x1FFFF
    n = int((alt_ft + 1000) / 25)
    alt = ((n & 0x7F0) << 1) | 0x10 | (n & 0xF)            # Q bit set, 25 ft steps
    me = (11 << 51) | (alt << 36) | (0 << 35) | (i << 34) | (yz << 17) | xz
    return _df17(icao, me)


def velocity(icao: int, gs_kt: float, track_deg: float, vrate_fpm: int) -> str:
    vew = gs_kt * math.sin(math.radians(track_deg))
    vns = gs_kt * math.cos(math.radians(track_deg))
    sew, sns = (1 if vew < 0 else 0), (1 if vns < 0 else 0)
    ew, ns = int(round(abs(vew))) + 1, int(round(abs(vns))) + 1
    svr = 1 if vrate_fpm < 0 else 0
    vr = int(round(abs(vrate_fpm) / 64)) + 1
    me = (19 << 51) | (1 << 48) | (sew << 42) | (ew << 32) | (sns << 31) | (ns << 21) | (1 << 20) | (svr << 19) | (vr << 10)
    return _df17(icao, me)


def modulate(hexmsgs, fs=RATE, gap_s=0.004, amp=0.5) -> np.ndarray:
    """Pulse-position-modulated Mode S bursts as complex baseband (random carrier phase each)."""
    over = 10
    hi = fs * over
    us = hi / 1e6
    out = []
    rng = np.random.default_rng(7)
    for hx in hexmsgs:
        bits = bin(int(hx, 16))[2:].zfill(len(hx) * 4)
        n = int((8 + len(bits)) * us) + int(us)
        env = np.zeros(n)
        for t0 in (0.0, 1.0, 3.5, 4.5):                 # preamble pulses (us)
            env[int(t0 * us):int((t0 + 0.5) * us)] = 1
        for k, b in enumerate(bits):
            t0 = 8 + k + (0 if b == "1" else 0.5)
            env[int(t0 * us):int((t0 + 0.5) * us)] = 1
        env = env[: len(env) // over * over].reshape(-1, over).mean(axis=1)
        ph = np.exp(1j * (rng.uniform(0, 2 * np.pi) + 2 * np.pi * 50e3 * np.arange(len(env)) / fs))
        out += [env * ph * amp, np.zeros(int(gap_s * fs))]
    return np.concatenate(out).astype(np.complex64)
