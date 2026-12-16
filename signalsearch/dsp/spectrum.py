"""Spectrum averaging, per-client zoom/pooling and automatic signal detection."""
from __future__ import annotations

import time

import numpy as np

DB_MIN, DB_STEP = -160.0, 0.625   # uint8 encoding: dB = DB_MIN + v * DB_STEP


class SpectrumAccumulator:
    def __init__(self, N: int, fs: float, fps: float = 20.0):
        self.N, self.fs = N, fs
        self.fps = fps
        self.acc = np.zeros(N, np.float64)
        self.count = 0
        self.samples = 0
        self.frame_samples = fs / fps
        self.avg = None              # slow average (for signal detection), dB
        self.latest = None           # latest frame, dB (fftshifted)
        self.norm = 10 * np.log10(0.25 * N * N)

    def add(self, X: np.ndarray, hop: int):
        # free Hann window in the frequency domain: 0.5X[k] - 0.25(X[k-1] + X[k+1])
        use = X if X.shape[0] <= 3 else X[:: max(1, X.shape[0] // 3)]
        Xw = 0.5 * use - 0.25 * (np.roll(use, 1, axis=1) + np.roll(use, -1, axis=1))
        self.acc += (Xw.real ** 2 + Xw.imag ** 2).sum(axis=0)
        self.count += use.shape[0]
        self.samples += X.shape[0] * hop
        if self.samples >= self.frame_samples and self.count:
            p = np.fft.fftshift(self.acc / self.count)
            db = 10 * np.log10(p + 1e-30) - self.norm
            self.acc[:] = 0
            self.count = 0
            self.samples = 0
            self.latest = db.astype(np.float32)
            self.avg = self.latest.copy() if self.avg is None or len(self.avg) != len(db) else \
                0.85 * self.avg + 0.15 * self.latest
            return self.latest
        return None


def view_frame(db: np.ndarray, fs: float, center: float, start: float, stop: float, width: int):
    """Pool the full-resolution spectrum down to `width` points between start..stop Hz (absolute).
    Uses max-pooling so narrow signals never disappear when zoomed out."""
    N = len(db)
    f0 = center - fs / 2
    i0 = int(np.clip(np.floor((start - f0) / fs * N), 0, N - 1))
    i1 = int(np.clip(np.ceil((stop - f0) / fs * N), i0 + 1, N))
    seg = db[i0:i1]
    width = int(max(64, min(width, 4096)))
    if len(seg) >= width:
        edges = np.linspace(0, len(seg), width + 1).astype(int)
        pooled = np.maximum.reduceat(seg, edges[:-1])
    else:
        x = np.linspace(0, len(seg) - 1, width)
        pooled = np.interp(x, np.arange(len(seg)), seg)
    a = f0 + i0 / N * fs
    b = f0 + i1 / N * fs
    v = np.clip((pooled - DB_MIN) / DB_STEP, 0, 255).astype(np.uint8)
    return a, b, v


class SignalFinder:
    """Detects carriers/transmissions in the averaged spectrum and keeps an activity log."""

    def __init__(self):
        self.active = {}
        self.log = []
        self.threshold_db = 10.0

    def scan(self, avg: np.ndarray, fs: float, center: float, now: float | None = None):
        now = now or time.time()
        N = len(avg)
        seg = max(16, N // 64)
        pad = (-N) % seg
        a = np.pad(avg, (0, pad), mode="edge").reshape(-1, seg)
        local_floor = np.repeat(np.percentile(a, 30, axis=1), seg)[:N]
        over = avg > local_floor + self.threshold_db
        # ignore DC spike region and band edges
        edge = int(N * 0.02)
        over[:edge] = False
        over[-edge:] = False
        dc = N // 2
        over[dc - 2:dc + 3] = False
        idx = np.flatnonzero(np.diff(np.concatenate([[0], over.astype(np.int8), [0]])))
        runs = idx.reshape(-1, 2)
        binhz = fs / N
        # merge runs closer than ~1.5 kHz (SSB voice and data tones belong to one signal)
        gap = max(1, int(1500 / binhz))
        merged = []
        for s_, e_ in runs:
            if merged and s_ - merged[-1][1] <= gap:
                merged[-1][1] = e_
            else:
                merged.append([s_, e_])
        runs = merged
        found = []
        for s, e in runs[:400]:
            if e - s < 1:
                continue
            p = 10 ** (avg[s:e] / 10)
            k = s + (np.arange(e - s) * p).sum() / p.sum()
            f = center - fs / 2 + k * binhz
            peak = float(avg[s:e].max())
            found.append(dict(freq=float(f), bw=float((e - s) * binhz), peak=peak,
                              snr=float(peak - local_floor[s:e].mean())))
        found.sort(key=lambda d: -d["snr"])
        found = found[:120]
        # activity tracking (rounded to 1 kHz buckets)
        seen = set()
        for d in found:
            key = int(round(d["freq"] / 1000.0))
            seen.add(key)
            a_ = self.active.get(key)
            if a_ is None:
                a_ = dict(first=now, hits=0)
                self.active[key] = a_
                self.log.append(dict(t=now, freq=d["freq"], peak=d["peak"], snr=d["snr"]))
                self.log = self.log[-300:]
            a_.update(last=now, hits=a_["hits"] + 1, **d)
        for k in list(self.active):
            if now - self.active[k]["last"] > 30:
                del self.active[k]
        return found
