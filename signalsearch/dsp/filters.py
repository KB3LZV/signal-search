"""Stateful filters and resamplers used throughout the receiver chain.

Everything here processes a stream in arbitrary-sized blocks and keeps the
state needed so block boundaries are seamless (no clicks, no phase jumps).
"""
from __future__ import annotations

from math import gcd

import numpy as np
from scipy import signal


class Rational:
    """Streaming polyphase resampler by up/down using scipy's upfirdn.

    The trick: keep a tail of T input samples where T*up covers the filter
    length and T is a multiple of `down`, so output sample positions stay
    aligned across blocks.
    """

    def __init__(self, up: int, down: int, cutoff: float = 0.9, taps_per_phase: int = 16,
                 beta: float = 8.0):
        g = gcd(int(up), int(down))
        self.up, self.down = int(up) // g, int(down) // g
        self.passthru = self.up == 1 and self.down == 1
        if self.passthru:
            return
        n = taps_per_phase * max(self.up, self.down) + 1
        fc = cutoff / max(self.up, self.down)
        self.h = (signal.firwin(n, fc, window=("kaiser", beta)) * self.up).astype(np.float32)
        L = len(self.h)
        T = -(-(L - 1) // self.up)
        T = -(-T // self.down) * self.down
        self.T = T
        self.tail = None
        self.pending = None

    @classmethod
    def for_rates(cls, fs_in: float, fs_out: float, **kw) -> "Rational":
        from fractions import Fraction
        fr = Fraction(fs_out / fs_in).limit_denominator(2000)
        return cls(fr.numerator, fr.denominator, **kw)

    def ratio(self) -> float:
        return 1.0 if self.passthru else self.up / self.down

    def process(self, x: np.ndarray) -> np.ndarray:
        if self.passthru:
            return x
        if self.pending is not None and len(self.pending):
            x = np.concatenate([self.pending, x])
        n = (len(x) // self.down) * self.down
        self.pending = x[n:].copy()
        x = x[:n]
        if n == 0:
            return x
        if self.tail is None:
            self.tail = np.zeros(self.T, dtype=x.dtype)
        buf = np.concatenate([self.tail, x])
        y = signal.upfirdn(self.h, buf, self.up, self.down)
        start = self.T * self.up // self.down
        out = y[start:start + n * self.up // self.down]
        self.tail = buf[-self.T:].copy()
        return out.astype(np.complex64 if np.iscomplexobj(out) else np.float32, copy=False)


class FIR:
    """Streaming FIR (real or complex taps) using lfilter with carried state."""

    def __init__(self, taps: np.ndarray):
        self.b = np.asarray(taps)
        self.zi = None

    def process(self, x: np.ndarray) -> np.ndarray:
        if len(x) == 0:
            return x
        if self.zi is None:
            dt = np.result_type(self.b, x)
            self.zi = np.zeros(len(self.b) - 1, dtype=dt)
        y, self.zi = signal.lfilter(self.b, 1.0, x, zi=self.zi)
        return y.astype(np.complex64 if np.iscomplexobj(y) else np.float32, copy=False)


class SOS:
    """Streaming IIR in second-order sections."""

    def __init__(self, sos: np.ndarray):
        self.sos = sos
        self.zi = None

    def process(self, x: np.ndarray) -> np.ndarray:
        if len(x) == 0:
            return x
        if self.zi is None:
            self.zi = signal.sosfilt_zi(self.sos) * 0.0
            if np.iscomplexobj(x):
                self.zi = self.zi.astype(np.complex128)
        y, self.zi = signal.sosfilt(self.sos, x, zi=self.zi)
        return y.astype(np.complex64 if np.iscomplexobj(y) else np.float32, copy=False)


class OnePole:
    """De-emphasis style single-pole low-pass (tau in seconds)."""

    def __init__(self, tau: float, fs: float):
        a = np.exp(-1.0 / (tau * fs))
        self.b, self.a = [1 - a], [1, -a]
        self.zi = np.zeros(1)

    def process(self, x):
        if len(x) == 0:
            return x
        y, self.zi = signal.lfilter(self.b, self.a, x, zi=self.zi)
        return y.astype(np.float32, copy=False)


class DCBlock:
    def __init__(self, r: float = 0.999):
        self.b, self.a = [1, -1], [1, -r]
        self.zi = None

    def process(self, x):
        if len(x) == 0:
            return x
        if self.zi is None:
            self.zi = np.zeros(1, dtype=np.result_type(x, np.float64))
        y, self.zi = signal.lfilter(self.b, self.a, x, zi=self.zi)
        return y.astype(x.dtype, copy=False)


class Notch:
    def __init__(self, f0: float, fs: float, q: float = 25.0):
        b, a = signal.iirnotch(f0, q, fs)
        self.b, self.a = b, a
        self.zi = np.zeros(max(len(a), len(b)) - 1)

    def process(self, x):
        if len(x) == 0:
            return x
        y, self.zi = signal.lfilter(self.b, self.a, x, zi=self.zi)
        return y.astype(np.float32, copy=False)


class NCO:
    """Continuous-phase complex mixer."""

    def __init__(self, freq: float, fs: float):
        self.set(freq, fs)
        self.phase = 0.0

    def set(self, freq: float, fs: float):
        self.dphi = -2 * np.pi * freq / fs

    def process(self, x: np.ndarray) -> np.ndarray:
        if self.dphi == 0.0 or len(x) == 0:
            return x
        ph = self.phase + self.dphi * np.arange(len(x))
        self.phase = float((self.phase + self.dphi * len(x)) % (2 * np.pi))
        return (x * np.exp(1j * ph)).astype(np.complex64, copy=False)


def bandpass_taps(lo: float, hi: float, fs: float, transition: float | None = None,
                  max_taps: int = 1023) -> np.ndarray:
    """Complex FIR passing [lo, hi] Hz (may be asymmetric/negative)."""
    lo, hi = min(lo, hi), max(lo, hi)
    width = max(hi - lo, 50.0)
    tw = transition or max(60.0, 0.06 * width)
    ntaps = int(min(max_taps, max(63, 3.8 * fs / tw)))
    ntaps |= 1
    half = min(width / 2, 0.49 * fs)
    lp = signal.firwin(ntaps, half, window=("kaiser", 7.0), fs=fs)
    fc = (lo + hi) / 2
    n = np.arange(ntaps) - (ntaps - 1) / 2
    return (lp * np.exp(2j * np.pi * fc * n / fs)).astype(np.complex64)
