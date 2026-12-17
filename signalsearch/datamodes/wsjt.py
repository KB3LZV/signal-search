"""Weak-signal modes decoded in UTC time slots by the WSJT-X / JS8Call command-line decoders.

The receiver's USB audio (12 kHz, exactly what the decoders want) is kept in a rolling buffer.
At the end of each slot the slot's audio is written to a WAV file and decoded:

    FT8 15 s, FT4 7.5 s, JT65 / JT9 60 s  -> jt9   (WSJT-X)
    WSPR 120 s (even minutes)              -> wsprd (WSJT-X)
    JS8 (Normal) 15 s                      -> js8   (JS8Call)
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import wave

import numpy as np

log = logging.getLogger("wsjt")

MODES = {
    # mode: (slot seconds, tool, args)
    "FT8": (15.0, "jt9", ["-8", "-d", "3"]),
    "FT4": (7.5, "jt9", ["-5", "-d", "3"]),
    "JT65": (60.0, "jt9", ["-6", "-d", "3"]),
    "JT9": (60.0, "jt9", ["-9", "-d", "3"]),
    "WSPR": (120.0, "wsprd", []),
    "JS8": (15.0, "js8", ["-8", "-b", "A", "-d", "3"]),
}
GRID = re.compile(r"^[A-R]{2}[0-9]{2}([a-x]{2})?$", re.I)
CALL = re.compile(r"^(?=.*\d)(?=.*[A-Z])[A-Z0-9/]{3,11}$")
JT9_LINE = re.compile(r"^\s*(\d{4,6})\s+(-?\d+)\s+(-?[\d.]+)\s+(\d+)\s+(\S)\s+(.*?)\s*$")
WSPR_LINE = re.compile(r"^\s*(\d{4})\s+(-?\d+)\s+(-?[\d.]+)\s+([\d.]+)\s+(-?\d+)\s+(.*?)\s*$")
CQ_WORDS = {"CQ", "QRZ", "DE"}
CQ_MODIFIERS = {"DX", "NA", "EU", "AS", "AF", "OC", "SA", "POTA", "SOTA", "TEST", "WW", "FD", "RU", "JA"}


def find(tool, configured=None):
    for c in (configured, shutil.which(tool), f"/usr/bin/{tool}", f"/usr/local/bin/{tool}"):
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def parse_message(msg: str) -> dict:
    """Pull out who is transmitting and their grid from an FT8/JT65-style message."""
    t = msg.upper().replace("<", "").replace(">", "").split()
    out = dict(cq=False)
    if not t:
        return out
    if t[0] in CQ_WORDS:
        out["cq"] = t[0] == "CQ"
        rest = t[1:]
        while rest and (rest[0] in CQ_MODIFIERS or (len(rest[0]) <= 3 and rest[0].isdigit())):
            rest = rest[1:]
        if rest and CALL.match(rest[0]):
            out["call"] = rest[0]
        if len(rest) > 1 and GRID.match(rest[1]) and rest[1] != "RR73":
            out["grid"] = rest[1]
    elif len(t) >= 2:
        out["to"] = t[0]
        if CALL.match(t[1]):
            out["call"] = t[1]
        if len(t) >= 3 and GRID.match(t[2]) and t[2] != "RR73":
            out["grid"] = t[2]
    return out


class SlotDecoder:
    def __init__(self, vfo, mode: str, exe: str, on_decodes, on_event):
        self.vfo, self.mode, self.exe = vfo, mode, exe
        self.period, _, self.args = MODES[mode]
        self.tool = os.path.basename(exe)
        self.on_decodes, self.on_event = on_decodes, on_event
        self.fs = 12000
        self.buf = np.zeros(0, np.int16)
        self.t_last = None
        self.lock = threading.Lock()
        self.tmp = tempfile.mkdtemp(prefix=f"ss-{mode.lower()}-")
        self.running = True
        self.info = dict(mode=mode, slots=0, decodes=0)
        self.latency = 0.25          # receiver pipeline delay, seconds
        threading.Thread(target=self._loop, daemon=True).start()

    def feed(self, audio: np.ndarray):
        pcm = np.clip(audio * 20000, -32767, 32767).astype(np.int16)
        with self.lock:
            self.buf = np.concatenate([self.buf, pcm])[-int(self.fs * (self.period * 2 + 10)):]
            self.t_last = time.time() - self.latency

    def _loop(self):
        while self.running:
            now = time.time()
            end = (now // self.period + 1) * self.period       # next slot boundary
            # FT8/FT4/JS8 transmissions stop before the boundary; give long modes a little slack
            time.sleep(max(0.0, end - now + 0.3))
            if not self.running:
                break
            with self.lock:
                if self.t_last is None:
                    continue
                n = int(self.period * self.fs)
                i_end = len(self.buf) - int((self.t_last - end) * self.fs)
                i_end = min(i_end, len(self.buf))
                i_start = i_end - n
                if i_start < -n * 0.25:               # not enough audio for this slot yet
                    continue
                seg = self.buf[max(0, i_start):i_end].copy()
            if len(seg) < n:
                seg = np.concatenate([np.zeros(n - len(seg), np.int16), seg])
            start = end - self.period
            threading.Thread(target=self._decode, args=(seg, start), daemon=True).start()

    def _decode(self, seg: np.ndarray, start: float):
        ts = time.gmtime(start)
        name = time.strftime("%y%m%d_%H%M%S" if self.period < 60 else "%y%m%d_%H%M", ts)
        wav = os.path.join(self.tmp, name + ".wav")
        with wave.open(wav, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.fs)
            w.writeframes(seg.tobytes())
        dial = float(self.vfo.freq)
        if self.tool.startswith("wsprd"):
            args = [self.exe, "-f", f"{dial / 1e6:.6f}", "-a", self.tmp, wav]
        else:
            args = [self.exe, *self.args, "-a", self.tmp, "-t", self.tmp, wav]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            r = subprocess.run(args, capture_output=True, text=True, timeout=max(30, self.period * 2),
                               cwd=self.tmp, creationflags=flags)
            text = r.stdout
        except Exception as e:
            self.on_event(self.vfo, dict(line=f"{self.mode} decoder error: {e}", info=self.info))
            text = ""
        finally:
            try:
                os.remove(wav)
            except OSError:
                pass
        decodes = self.parse(text, start, dial)
        self.info.update(slots=self.info["slots"] + 1, decodes=self.info["decodes"] + len(decodes),
                         last_slot=time.strftime("%H:%M:%S", ts), last_count=len(decodes))
        self.on_decodes(self.vfo, decodes, self.info)

    def parse(self, text: str, start: float, dial: float):
        out = []
        for line in text.splitlines():
            if "DecodeFinished" in line or not line.strip():
                continue
            if self.tool.startswith("wsprd"):
                m = WSPR_LINE.match(line)
                if not m:
                    continue
                snr, dt, fmhz, drift, msg = int(m.group(2)), float(m.group(3)), float(m.group(4)), m.group(5), m.group(6)
                parts = msg.split()
                d = dict(snr=snr, dt=dt, df=round(fmhz * 1e6 - dial), freq=round(fmhz * 1e6), msg=msg,
                         call=parts[0] if parts else None, grid=parts[1] if len(parts) > 1 and GRID.match(parts[1]) else None,
                         dbm=parts[2] if len(parts) > 2 else None, cq=False)
            else:
                m = JT9_LINE.match(line)
                if not m:
                    continue
                snr, dt, df, msg = int(m.group(2)), float(m.group(3)), int(m.group(4)), m.group(6)
                msg = re.sub(r"\s+[a?]\d?\s*$", "", msg).strip()       # strip AP / quality markers
                d = dict(snr=snr, dt=dt, df=df, freq=round(dial + df), msg=msg, **parse_message(msg))
            d.update(t=start, mode=self.mode, dial=dial)
            if d.get("grid"):
                try:
                    from ..finder.geo import from_grid
                    d["lat"], d["lon"] = (round(v, 3) for v in from_grid(d["grid"]))
                except Exception:
                    pass
            out.append(d)
        return out

    def stop(self):
        self.running = False
        shutil.rmtree(self.tmp, ignore_errors=True)
