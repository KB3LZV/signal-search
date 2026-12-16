"""Built-in demo source: a synthetic band full of signals so the interface can be
explored (and tested) without any SDR hardware attached. Also: IQ file playback."""
from __future__ import annotations

import time
import wave

import numpy as np

from .base import Source


def _voice(t, seed):
    """Speech-like audio: a few formant-ish harmonics with syllabic envelope."""
    rng = np.random.default_rng(seed)
    ph = 2 * np.pi * (110 * t - 40 / (2 * np.pi * 0.7) * np.cos(2 * np.pi * 0.7 * t + seed))
    a = sum((0.6 / k) * np.sin(k * ph + rng.uniform(0, 6)) for k in range(1, 9))
    env = np.clip(np.sin(2 * np.pi * 3.1 * t + seed) * 0.7 + 0.4, 0, 1) * \
        (0.5 + 0.5 * np.sin(2 * np.pi * 0.31 * t + seed * 2) > 0.15)
    return (a * env).astype(np.float32)


class DemoSource(Source):
    kind = "demo"
    label = "Demo band (no hardware)"
    rates = [1.024e6, 2.048e6]

    # (freq Hz, kind, level dB, extra)
    SIGNALS = [
        (146.520e6, "nfm", -38, dict(ctcss=0, duty=0.55, seed=1)),
        (146.940e6, "nfm", -32, dict(ctcss=107.2, duty=0.7, seed=2)),
        (147.195e6, "nfm", -45, dict(ctcss=156.7, duty=0.35, seed=3)),
        (146.700e6, "nfm", -50, dict(ctcss=0, duty=0.25, seed=4)),
        (146.400e6, "cw", -42, dict(wpm=18)),
        (146.850e6, "am", -40, dict(seed=5)),
        (146.150e6, "usb", -44, dict(seed=6)),
        (146.300e6, "carrier", -30, {}),
        (147.360e6, "fsk", -40, dict(rate=4800)),
        # a little HF so the band sweep / SSB features can be tried without hardware
        (7.030e6, "cw", -50, dict(wpm=22)),
        (7.074e6, "usb", -55, dict(seed=8)),
        (7.188e6, "lsb", -46, dict(seed=9, duty=0.8)),
        (7.255e6, "lsb", -52, dict(seed=10, duty=0.6)),
        (9.580e6, "am", -38, dict(seed=11)),
        (9.650e6, "am", -48, dict(seed=12)),
        (10.000e6, "am", -52, dict(seed=13)),
        (14.230e6, "usb", -50, dict(seed=14, duty=0.7)),
        (14.074e6, "usb", -56, dict(seed=15)),
    ]

    def __init__(self, rate=2.048e6, center=146.70e6):
        super().__init__()
        self.rate, self.center = float(rate), float(center)
        self.t = 0
        self.t_wall = None
        self.gains = {"overall": 30.0}
        self.rng = np.random.default_rng(7)
        self.ph = {}

    def open(self):
        self.t_wall = time.time()

    def read(self, n):
        fs = self.rate
        # pace to real time
        if self.t_wall is not None:
            target = self.t_wall + (self.t + n) / fs
            d = target - time.time()
            if d > 0:
                time.sleep(d)
        t = (self.t + np.arange(n)) / fs
        g = 10 ** ((self.gains.get("overall", 30) - 30) / 20)
        noise = (self.rng.standard_normal(n) + 1j * self.rng.standard_normal(n)).astype(np.complex64)
        x = noise * np.float32(10 ** (-75 / 20) * np.sqrt(fs / 2.048e6 * 30))
        # audio-rate time base for modulation (decimate for speed, then hold)
        for si, (f, kind, lvl, ex) in enumerate(self.SIGNALS):
            off = f - self.center
            if abs(off) > fs / 2 * 0.95:
                continue
            amp = np.float32(10 ** (lvl / 20))
            if kind in ("nfm", "am", "usb", "lsb"):
                on = (np.sin(2 * np.pi * t[0] / (9 + ex.get("seed", 1)) + ex.get("seed", 1)) + 1) / 2 < ex.get("duty", 0.6)
                if kind == "nfm" and not on:
                    continue
                ta = t[::32]
                m = _voice(ta, ex.get("seed", 1))
                m = np.repeat(m, 32)[:n]
                if kind == "nfm":
                    dev = 3000 * m
                    if ex.get("ctcss"):
                        dev = dev + 450 * np.sin(2 * np.pi * ex["ctcss"] * t)
                    ph = self.ph.get(si, 0.0) + 2 * np.pi * np.cumsum(off + dev) / fs
                    self.ph[si] = float(ph[-1] % (2 * np.pi))
                    x += amp * np.exp(1j * ph).astype(np.complex64)
                elif kind == "am":
                    x += (amp * (1 + 0.7 * m) * np.exp(2j * np.pi * off * t)).astype(np.complex64)
                else:
                    if on:
                        # SSB-ish: a few tones following the voice envelope
                        env = np.abs(m)
                        sgn = -1 if kind == "lsb" else 1
                        s = sum(np.exp(2j * np.pi * (off + sgn * k) * t) for k in (420, 910, 1530))
                        x += (amp * env * s / 3).astype(np.complex64)
            elif kind == "cw":
                keying = (np.floor(t * ex["wpm"] / 1.2 * 2) % 7 < 3).astype(np.float32)
                x += (amp * keying * np.exp(2j * np.pi * off * t)).astype(np.complex64)
            elif kind == "carrier":
                x += (amp * np.exp(2j * np.pi * off * t)).astype(np.complex64)
            elif kind == "fsk":
                if (int(t[0] * 0.25) % 3) == 0:
                    sym = self.rng.integers(0, 2, int(np.ceil(n * ex["rate"] / fs)) + 1)
                    bits = np.repeat(sym * 2 - 1, int(fs / ex["rate"]) + 1)[:n]
                    ph = self.ph.get(si, 0.0) + 2 * np.pi * np.cumsum(off + bits * 1800.0) / fs
                    self.ph[si] = float(ph[-1] % (2 * np.pi))
                    x += (amp * np.exp(1j * ph)).astype(np.complex64)
        self.t += n
        return x * np.float32(g)

    def describe(self):
        d = super().describe()
        d.update(gains=[dict(name="overall", min=0, max=50, step=1, value=self.gains["overall"])],
                 freq_range=[0.5e6, 500e6])
        return d


class IQFileSource(Source):
    """Plays back IQ recordings (2-channel WAV int16/float, or raw .cu8/.cs16/.cf32)."""
    kind = "file"
    label = "IQ file"

    def __init__(self, path: str, rate: float | None = None, center: float = 100e6, loop: bool = True):
        super().__init__()
        self.path, self.loop = path, loop
        self.center = float(center)
        self.label = f"IQ file: {path.split('/')[-1]}"
        p = path.lower()
        if p.endswith(".wav"):
            w = wave.open(path, "rb")
            assert w.getnchannels() == 2, "IQ WAV must be 2 channels"
            self.rate = float(w.getframerate())
            sw = w.getsampwidth()
            raw = w.readframes(w.getnframes())
            w.close()
            dt = {1: np.uint8, 2: np.int16, 4: np.int32}[sw]
            s = np.frombuffer(raw, dt).astype(np.float32)
            s = (s - 127.5) / 128 if sw == 1 else s / float(np.iinfo(dt).max)
        else:
            self.rate = float(rate or 2.048e6)
            if p.endswith(".cu8"):
                s = (np.fromfile(path, np.uint8).astype(np.float32) - 127.5) / 128
            elif p.endswith(".cs16"):
                s = np.fromfile(path, np.int16).astype(np.float32) / 32768
            else:
                s = np.fromfile(path, np.float32)
        self.data = (s[0::2] + 1j * s[1::2]).astype(np.complex64)
        self.pos = 0
        self.t_wall = None
        self.n = 0
        # center frequency from the filename if present, e.g. ..._146520000Hz_...
        import re
        m = re.search(r"(\d{5,11})Hz", path)
        if m:
            self.center = float(m.group(1))

    def open(self):
        self.t_wall = time.time()

    def read(self, n):
        target = self.t_wall + (self.n + n) / self.rate
        d = target - time.time()
        if d > 0:
            time.sleep(d)
        out = np.empty(n, np.complex64)
        k = 0
        while k < n:
            take = min(n - k, len(self.data) - self.pos)
            out[k:k + take] = self.data[self.pos:self.pos + take]
            k += take
            self.pos += take
            if self.pos >= len(self.data):
                if not self.loop:
                    out[k:] = 0
                    break
                self.pos = 0
        self.n += n
        return out

    def set_center(self, f):
        pass   # recording is fixed

    def describe(self):
        d = super().describe()
        d.update(freq_range=[self.center - self.rate / 2, self.center + self.rate / 2])
        return d
