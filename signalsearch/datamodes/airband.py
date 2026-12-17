"""VDL Mode 2 (dumpvdl2) and HFDL (dumphfdl): the radio's raw IQ is piped to the decoder, which
prints one JSON object per decoded frame. We pull out what matters for the map and message list:
aircraft address, registration, flight, ACARS label/text, and any position report.
"""
from __future__ import annotations

import json
import logging
import queue
import subprocess
import threading
import time

import numpy as np

log = logging.getLogger("airband")

# VDL2: the usual channels (MHz). 136.975 is the common signalling channel worldwide.
VDL2_CHANNELS = [136.650, 136.700, 136.725, 136.775, 136.800, 136.825, 136.875, 136.900, 136.975]
VDL2_RATE = 2.1e6               # dumpvdl2 needs a multiple of 105 kHz: 2.1 MSPS = oversample 20

# HFDL ground-station frequencies (kHz), grouped into spans one radio setting can cover
HFDL_FREQS = [2941, 2944, 2992, 2998, 3007, 3016, 3455, 3497, 3900, 4654, 4660, 4672, 4681, 4687,
              5451, 5502, 5508, 5514, 5529, 5538, 5544, 5547, 5583, 5589, 5622, 5652, 5655, 5720,
              6529, 6532, 6535, 6559, 6565, 6589, 6596, 6619, 6628, 6646, 6652, 6661, 6712,
              8825, 8834, 8843, 8885, 8886, 8894, 8912, 8921, 8927, 8936, 8939, 8942, 8948, 8957, 8977,
              10027, 10030, 10060, 10063, 10066, 10075, 10081, 10084, 10087, 10093,
              11184, 11288, 11306, 11312, 11318, 11321, 11327, 11348, 11354, 11384, 11387,
              13264, 13270, 13276, 13303, 13312, 13315, 13321, 13324, 13342, 13351, 13354, 15025,
              17901, 17912, 17916, 17919, 17922, 17928, 17934, 17958, 17967, 17985,
              21928, 21931, 21934, 21937, 21949, 21955, 21982, 21990, 21997]
HFDL_BANDS = {"5 MHz": (5451, 5720), "6.5 MHz": (6529, 6712), "8.9 MHz": (8825, 8977), "10 MHz": (10027, 10093),
              "11.3 MHz": (11184, 11387), "13.3 MHz": (13264, 13354), "17.9 MHz": (17901, 17985),
              "21.9 MHz": (21928, 21997), "8.9 + 10 MHz": (8825, 10093)}


def hfdl_plan(band: str, rate: float):
    lo, hi = HFDL_BANDS.get(band, HFDL_BANDS["8.9 MHz"])
    freqs = [f for f in HFDL_FREQS if lo <= f <= hi]
    center = (lo + hi) / 2 * 1e3
    usable = rate * 0.8 / 2
    freqs = [f for f in freqs if abs(f * 1e3 - center) < usable]
    return center, freqs


def vdl2_plan(rate: float):
    center = 136.8125e6
    return center, [f for f in VDL2_CHANNELS if abs(f * 1e6 - center) < rate * 0.4]


class ExternalIQDecoder:
    """Runs an IQ-on-stdin, JSON-on-stdout decoder and hands each frame to on_message."""

    def __init__(self, kind, args, fmt, on_message):
        self.kind, self.fmt, self.on_message = kind, fmt, on_message
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        log.info("starting %s", " ".join(args))
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, creationflags=flags)
        self.running = True
        self.q = queue.Queue(maxsize=48)
        self.info = dict(frames=0)
        self.errors = []
        threading.Thread(target=self._writer, daemon=True).start()
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._stderr, daemon=True).start()

    def feed(self, x: np.ndarray):
        if not self.running:
            return
        if self.fmt == "CF32":
            b = x.astype(np.complex64).tobytes()
        else:
            s = np.empty(2 * len(x), np.int16)
            s[0::2] = np.clip(x.real * 32767, -32767, 32767)
            s[1::2] = np.clip(x.imag * 32767, -32767, 32767)
            b = s.tobytes()
        try:
            self.q.put_nowait(b)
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

    def _reader(self):
        for raw in iter(self.proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("{"):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            m = summarize(d)
            if m:
                self.info["frames"] += 1
                self.info["last"] = m.get("flight") or m.get("reg") or m.get("hex") or ""
                self.on_message(m)
        self.running = False

    def _stderr(self):
        for raw in iter(self.proc.stderr.readline, b""):
            t = raw.decode("utf-8", "replace").strip()
            if t:
                self.errors = (self.errors + [t])[-20:]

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


def vdl2(exe, center, freqs, rate, on_message):
    over = int(round(rate / 105000))
    args = [exe, "--iq-file", "-", "--sample-format", "S16_LE", "--oversample", str(over),
            "--centerfreq", str(int(center)), *[str(int(round(f * 1e6))) for f in freqs],
            "--output", "decoded:json:file:path=-"]
    return ExternalIQDecoder("vdl2", args, "S16", on_message)


def hfdl(exe, center_hz, freqs_khz, rate, on_message):
    args = [exe, "--iq-file", "-", "--sample-format", "CF32", "--sample-rate", str(int(rate)),
            "--centerfreq", f"{center_hz / 1e3:.3f}", *[str(f) for f in freqs_khz],
            "--output", "decoded:json:file:path=-"]
    return ExternalIQDecoder("hfdl", args, "CF32", on_message)


# ------------------------------------------------------------------ JSON -> flat message
def _walk(d, path=()):
    if isinstance(d, dict):
        for k, v in d.items():
            yield path + (k,), v
            yield from _walk(v, path + (k,))
    elif isinstance(d, list):
        for i, v in enumerate(d):
            yield from _walk(v, path + (i,))


def summarize(d: dict) -> dict | None:
    kind = "vdl2" if "vdl2" in d else "hfdl" if "hfdl" in d else None
    if not kind:
        return None
    top = d[kind]
    m = dict(src=kind, t=time.time(), freq=top.get("freq"), level=top.get("sig_level"))
    for path, v in _walk(top):
        k = path[-1]
        if k == "acars" and isinstance(v, dict):
            m.update(reg=(v.get("reg") or "").lstrip("."), flight=v.get("flight") or m.get("flight"),
                     label=v.get("label"), text=(v.get("msg_text") or "").strip(), mode=v.get("mode"),
                     block=v.get("blk_id"), msgno=v.get("msg_num"))
        elif k in ("pos", "loc") and isinstance(v, dict) and "lat" in v and "lon" in v:
            m["lat"], m["lon"] = round(float(v["lat"]), 4), round(float(v["lon"]), 4)
        elif k == "alt" and isinstance(v, (int, float)) and "alt" not in m:
            m["alt"] = v
        elif k == "flight_id" and isinstance(v, str):
            m["flight"] = v.strip()
        elif k == "icao" and isinstance(v, str):
            m["hex"] = v.lower()
        elif k == "src" and isinstance(v, dict):
            if v.get("type") == "Aircraft" and v.get("addr"):
                m["hex"] = str(v["addr"]).lower()
            elif v.get("type") == "Ground station":
                m["ground"] = v.get("addr") or v.get("id")
                m["uplink"] = True
        elif k == "type" and isinstance(v, dict) and v.get("name") and "msg_type" not in m:
            m["msg_type"] = v["name"]
    return m
