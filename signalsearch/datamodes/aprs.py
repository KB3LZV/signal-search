"""APRS: Dire Wolf bridge (RF), APRS-IS client (internet, optional), packet parser and station list.

The parser understands the packet types you meet on 144.390 MHz: uncompressed and compressed
positions, Mic-E, objects, items, weather, status, messages and third-party (igate) packets.
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import socket
import subprocess
import tempfile
import threading
import time

import numpy as np

from .. import __version__

log = logging.getLogger("aprs")

# ------------------------------------------------------------------ parsing


def _b91(s: str) -> int:
    v = 0
    for ch in s:
        v = v * 91 + (ord(ch) - 33)
    return v


def _uncompressed(p: str):
    """'DDMM.mmN/DDDMM.mmW>' -> lat, lon, table, code, rest. Ambiguity spaces are treated as zeros."""
    m = re.match(r"^(\d{2})([\d ]{2})\.([\d ]{2})([NS])(.)(\d{3})([\d ]{2})\.([\d ]{2})([EW])(.)", p)
    if not m:
        return None
    f = lambda x: float(x.replace(" ", "0"))
    lat = f(m.group(1)) + f(m.group(2) + "." + m.group(3)) / 60
    lon = f(m.group(6)) + f(m.group(7) + "." + m.group(8)) / 60
    if m.group(4) == "S":
        lat = -lat
    if m.group(9) == "W":
        lon = -lon
    return lat, lon, m.group(5), m.group(10), p[19:]


def _compressed(p: str):
    if len(p) < 13 or not re.match(r"^[/\\A-Za-j0-9]", p):
        return None
    try:
        lat = 90 - _b91(p[1:5]) / 380926.0
        lon = -180 + _b91(p[5:9]) / 190463.0
    except Exception:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    table = p[0]
    if table in "abcdefghij":
        table = str("abcdefghij".index(table))
    out = dict(lat=lat, lon=lon, table=table, code=p[9])
    cs = p[10:12]
    t = ord(p[12]) - 33 if len(p) > 12 else 0
    if cs[0] != " ":
        if (t >> 3) & 3 == 2:                         # GGA altitude
            out["alt_m"] = round((1.002 ** _b91(cs)) * 0.3048, 1)
        elif "!" <= cs[0] <= "z":
            c, s = ord(cs[0]) - 33, ord(cs[1]) - 33
            if c <= 89:
                out["course"] = c * 4
                out["speed_kmh"] = round(((1.08 ** s) - 1) * 1.852, 1)
    return out, p[13:]


def _extras(comment: str, d: dict):
    m = re.match(r"^(\d{3})/(\d{3})", comment)
    if m and d.get("code") != "_":
        d["course"] = int(m.group(1)) % 360
        d["speed_kmh"] = round(int(m.group(2)) * 1.852, 1)
        comment = comment[7:]
    m = re.search(r"/A=(-?\d{6})", comment)
    if m:
        d["alt_m"] = round(int(m.group(1)) * 0.3048, 1)
        comment = comment.replace(m.group(0), "")
    return comment.strip()


WX_FIELDS = [("wind_dir", r"^(\d{3}|\.\.\.)/"), ("wind_mph", r"^/(\d{3}|\.\.\.)"),
             ("gust_mph", r"g(\d{3})"), ("temp_f", r"t(-?\d{2,3})"), ("rain_1h_in", r"r(\d{3})"),
             ("rain_24h_in", r"p(\d{3})"), ("rain_mid_in", r"P(\d{3})"), ("humidity", r"h(\d{2})"),
             ("pressure_mb", r"b(\d{5})")]


def _weather(s: str):
    w = {}
    m = re.match(r"^(\d{3}|\.{3})/(\d{3}|\.{3})", s)
    if m:
        if m.group(1).isdigit():
            w["wind_dir"] = int(m.group(1))
        if m.group(2).isdigit():
            w["wind_mph"] = int(m.group(2))
        s = s[7:]
    m = re.match(r"^c(\d{3}|\.{3})s(\d{3}|\.{3})", s)     # positionless form
    if m:
        if m.group(1).isdigit():
            w["wind_dir"] = int(m.group(1))
        if m.group(2).isdigit():
            w["wind_mph"] = int(m.group(2))
        s = s[8:]
    for key, rx in WX_FIELDS[2:]:
        m = re.search(rx, s)
        if m:
            v = int(m.group(1))
            if key.startswith("rain"):
                v = v / 100.0
            if key == "pressure_mb":
                v = v / 10.0
            if key == "humidity" and v == 0:
                v = 100
            w[key] = v
    return w


def _mic_e(dest: str, info: str):
    dest = dest.split("-")[0]
    if len(dest) < 6 or len(info) < 9:
        return None
    digits = []
    for ch in dest[:6]:
        if ch.isdigit():
            digits.append(int(ch))
        elif "A" <= ch <= "J":
            digits.append(ord(ch) - 65)
        elif "P" <= ch <= "Y":
            digits.append(ord(ch) - 80)
        elif ch in "KLZ":
            digits.append(0)
        else:
            return None
    lat = digits[0] * 10 + digits[1] + (digits[2] * 10 + digits[3] + (digits[4] * 10 + digits[5]) / 100) / 60
    north = "P" <= dest[3] <= "Z"
    lon_off = 100 if "P" <= dest[4] <= "Z" else 0
    west = "P" <= dest[5] <= "Z"
    b = [ord(c) for c in info[1:9]]
    d = b[0] - 28 + lon_off
    if 180 <= d <= 189:
        d -= 80
    elif 190 <= d <= 199:
        d -= 190
    mnt = b[1] - 28
    if mnt >= 60:
        mnt -= 60
    lon = d + (mnt + (b[2] - 28) / 100) / 60
    sp = (b[3] - 28) * 10 + (b[4] - 28) // 10
    crs = ((b[4] - 28) % 10) * 100 + (b[5] - 28)
    if sp >= 800:
        sp -= 800
    if crs >= 400:
        crs -= 400
    out = dict(lat=lat if north else -lat, lon=-lon if west else lon, code=info[7], table=info[8],
               speed_kmh=round(sp * 1.852, 1), course=crs % 360)
    comment = info[9:]
    m = re.search(r"(.{3})\}", comment)
    if m:
        try:
            out["alt_m"] = _b91(m.group(1)) - 10000
            comment = comment.replace(m.group(0), "")
        except Exception:
            pass
    comment = re.sub(r"^[`'\x1c\x1d>\]]", "", comment)          # radio type markers
    comment = re.sub(r"[_=\]\"\^~\x1c\x1d]\d?$", "", comment) if len(comment) <= 2 else comment
    if not (-90 <= out["lat"] <= 90 and -180 <= out["lon"] <= 180):
        return None
    out["comment"] = comment.strip()
    return out


def parse(line: str) -> dict | None:
    """Parse a TNC2-format packet 'SRC>DEST,PATH:info'."""
    m = re.match(r"^([A-Za-z0-9\-]{1,9})>([^,:]+)((?:,[^,:]+)*):(.*)$", line.strip("\r\n"))
    if not m:
        return None
    src, dest, path, info = m.group(1).upper(), m.group(2), m.group(3).lstrip(","), m.group(4)
    pkt = dict(src=src, dest=dest, path=path, raw=line.strip(), type="other")
    if not info:
        return pkt
    dti = info[0]
    try:
        if dti == "}":                                   # third-party (igate) traffic
            inner = parse(info[1:])
            if inner:
                inner["via"] = src
                return inner
        if dti in "!=/@":
            body = info[1:]
            if dti in "/@":
                pkt["timestamp"] = body[:7]
                body = body[7:]
            pkt["messaging"] = dti in "=@"
            u = _uncompressed(body)
            if u:
                lat, lon, table, code, rest = u
                pkt.update(type="position", lat=lat, lon=lon, table=table, code=code)
                if code == "_":
                    pkt["type"] = "weather"
                    pkt["weather"] = _weather(rest)
                    rest = ""
                pkt["comment"] = _extras(rest, pkt)
            else:
                c = _compressed(body)
                if c:
                    d, rest = c
                    pkt.update(type="position", **d)
                    if d["code"] == "_":
                        pkt["type"] = "weather"
                        pkt["weather"] = _weather(rest)
                        rest = ""
                    pkt["comment"] = rest.strip()
        elif dti in "`'\x1c\x1d":
            d = _mic_e(dest, info)
            if d:
                pkt.update(type="position", mic_e=True, **d)
        elif dti == ";":                                 # object
            name, alive, body = info[1:10].strip(), info[10] == "*", info[18:]
            pkt.update(type="object", name=name, alive=alive)
            u = _uncompressed(body)
            if u:
                lat, lon, table, code, rest = u
                pkt.update(lat=lat, lon=lon, table=table, code=code, comment=_extras(rest, pkt))
            else:
                c = _compressed(body)
                if c:
                    pkt.update(**c[0], comment=c[1].strip())
        elif dti == ")":                                 # item
            m2 = re.match(r"^\)([^!_]{3,9})([!_])(.*)$", info)
            if m2:
                pkt.update(type="object", name=m2.group(1).strip(), alive=m2.group(2) == "!")
                u = _uncompressed(m2.group(3))
                if u:
                    lat, lon, table, code, rest = u
                    pkt.update(lat=lat, lon=lon, table=table, code=code, comment=_extras(rest, pkt))
        elif dti == ":":                                 # message
            if len(info) >= 11 and info[10] == ":":
                to, text = info[1:10].strip(), info[11:]
                mid = None
                if "{" in text:
                    text, mid = text.rsplit("{", 1)
                kind = "ack" if text.startswith("ack") else "rej" if text.startswith("rej") else "message"
                if to.startswith("BLN"):
                    kind = "bulletin"
                pkt.update(type=kind, to=to, text=text, msgid=mid)
        elif dti == ">":
            pkt.update(type="status", text=info[1:])
        elif dti == "_":
            pkt.update(type="weather", weather=_weather(info[9:]), timestamp=info[1:9])
        elif dti == "$" and info.startswith(("$GPRMC", "$GNRMC", "$GPGGA", "$GNGGA")):
            f = info.split(",")
            try:
                i = 3 if "RMC" in f[0] else 2
                la, ns, lo, ew = f[i], f[i + 1], f[i + 2], f[i + 3]
                lat = int(la[:2]) + float(la[2:]) / 60
                lon = int(lo[:3]) + float(lo[3:]) / 60
                pkt.update(type="position", lat=-lat if ns == "S" else lat, lon=-lon if ew == "W" else lon,
                           table="/", code=">")
            except (ValueError, IndexError):
                pass
        elif dti == "T":
            pkt.update(type="telemetry", text=info[:80])
    except Exception as e:                               # never let one odd packet break the stream
        pkt["error"] = str(e)
    for k in ("lat", "lon"):
        if k in pkt:
            pkt[k] = round(pkt[k], 5)
    return pkt


# ------------------------------------------------------------------ station list

class Stations:
    def __init__(self, max_age=6 * 3600):
        self.stations: dict[str, dict] = {}
        self.packets: list[dict] = []
        self.messages: list[dict] = []
        self.max_age = max_age
        self.lock = threading.Lock()

    def add(self, pkt: dict, source="rf", freq=None) -> dict:
        now = time.time()
        pkt = dict(pkt, t=now, source=source, freq=freq)
        with self.lock:
            self.packets.append(pkt)
            self.packets = self.packets[-1000:]
            if pkt["type"] in ("message", "bulletin", "ack", "rej"):
                self.messages.append(pkt)
                self.messages = self.messages[-300:]
            key = pkt.get("name") if pkt["type"] == "object" else pkt["src"]
            st = self.stations.get(key) or dict(call=key, first=now, track=[], count=0)
            st.update(last=now, count=st["count"] + 1, source=source if st.get("source") != "rf" else "rf",
                      path=pkt.get("path"), via=pkt.get("via"), last_type=pkt["type"], raw=pkt["raw"])
            if pkt["type"] == "object":
                st["object"] = True
                st["owner"] = pkt["src"]
                st["alive"] = pkt.get("alive", True)
            for k in ("lat", "lon", "table", "code", "course", "speed_kmh", "alt_m", "weather", "comment"):
                if pkt.get(k) not in (None, ""):
                    st[k] = pkt[k]
            if pkt["type"] == "status":
                st["status"] = pkt.get("text")
            if pkt.get("lat") is not None:
                tr = st["track"]
                if not tr or (abs(tr[-1][0] - pkt["lat"]) > 1e-5 or abs(tr[-1][1] - pkt["lon"]) > 1e-5):
                    tr.append([pkt["lat"], pkt["lon"], round(now)])
                    st["track"] = tr[-60:]
            self.stations[key] = st
            if len(self.stations) > 3000:
                self.prune(now)
            return st

    def prune(self, now=None):
        now = now or time.time()
        for k in [k for k, v in self.stations.items() if now - v["last"] > self.max_age]:
            del self.stations[k]

    def snapshot(self, since=0.0):
        with self.lock:
            self.prune()
            return [v for v in self.stations.values() if v["last"] >= since]


# ------------------------------------------------------------------ Dire Wolf (RF)

UNESC = re.compile(r"<0x([0-9a-fA-F]{2})>")
LINE = re.compile(r"^\[[^\]]*\]\s+(.+)$")


class DirewolfDecoder:
    """Feeds NFM discriminator audio (48 kHz) to Dire Wolf on stdin and parses its decoded packets."""

    def __init__(self, vfo, exe, on_packet, on_event):
        self.vfo, self.on_packet, self.on_event = vfo, on_packet, on_event
        self.info, self.lines = {}, []
        self.tmp = tempfile.mkdtemp(prefix="ss-direwolf-")
        conf = os.path.join(self.tmp, "direwolf.conf")
        with open(conf, "w") as f:
            f.write("ADEVICE stdin null\nACHANNELS 1\nCHANNEL 0\nMYCALL N0CALL\nMODEM 1200\nAGWPORT 0\n")
        args = [exe, "-c", conf, "-r", "48000", "-b", "16", "-n", "1", "-t", "0", "-q", "hd", "-"]
        log.info("starting %s", " ".join(args))
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     bufsize=0, cwd=self.tmp, creationflags=flags)
        self.running = True
        import queue
        self.q = queue.Queue(maxsize=64)
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._writer, daemon=True).start()

    def feed(self, audio: np.ndarray):
        if not self.running:
            return
        try:
            self.q.put_nowait(np.clip(audio * 9000, -32767, 32767).astype("<i2").tobytes())
        except Exception:
            pass

    def _writer(self):
        import queue
        while self.running:
            try:
                b = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.proc.stdin.write(b)
            except (BrokenPipeError, OSError, ValueError):
                self.running = False

    def _reader(self):
        for raw in iter(self.proc.stdout.readline, b""):
            line = raw.decode("latin-1", "replace").rstrip()
            m = LINE.match(line)
            if not m:
                continue
            tnc2 = UNESC.sub(lambda x: chr(int(x.group(1), 16)), m.group(1)).rstrip("\r\n")
            pkt = parse(tnc2)
            if pkt:
                self.info = dict(last=pkt["src"], packets=self.info.get("packets", 0) + 1)
                self.on_packet(self.vfo, pkt)
        self.running = False

    def stop(self):
        self.running = False
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.terminate()
            self.proc.wait(2)
        except Exception:
            self.proc.kill()


# ------------------------------------------------------------------ APRS-IS (internet, receive only)

class AprsIs:
    """Read-only APRS-IS feed for stations around the receiver (no transmit, passcode -1)."""

    def __init__(self, on_packet, host="rotate.aprs2.net", port=14580):
        self.on_packet, self.host, self.port = on_packet, host, port
        self.task = None
        self.status = "off"
        self.filter = ""

    def start(self, lat, lon, radius_km, callsign=""):
        self.stop()
        self.filter = f"r/{lat:.3f}/{lon:.3f}/{int(radius_km)}"
        self.call = (callsign or "N0CALL").upper()
        self.task = asyncio.ensure_future(self._run())

    def stop(self):
        if self.task:
            self.task.cancel()
            self.task = None
        self.status = "off"

    async def _run(self):
        while True:
            try:
                self.status = "connecting"
                r, w = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), 15)
                w.write(f"user {self.call} pass -1 vers SignalSearch {__version__} filter {self.filter}\r\n".encode())
                await w.drain()
                self.status = "connected"
                while True:
                    line = await asyncio.wait_for(r.readline(), 120)
                    if not line:
                        break
                    s = line.decode("latin-1", "replace").strip()
                    if not s or s.startswith("#"):
                        continue
                    pkt = parse(s)
                    if pkt:
                        self.on_packet(None, pkt, source="internet")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.info("APRS-IS: %s", e)
            self.status = "reconnecting"
            await asyncio.sleep(20)


def distance_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1, math.sqrt(a)))
