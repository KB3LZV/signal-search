"""Overlap-save FFT channelizer ("fast DDC").

One forward FFT of the wideband IQ is shared by the spectrum display and by
every receiver (VFO). Each VFO pulls the bins around its frequency, applies
its channel filter in the frequency domain, and runs a small inverse FFT. That
gives a frequency shift, a sharp channel filter and decimation in one step,
which is what lets a Raspberry Pi 5 run several receivers at once.
"""
from __future__ import annotations

import numpy as np
import scipy.fft as sfft
from numpy.lib.stride_tricks import as_strided
from scipy import signal


def choose_fft_size(fs: float) -> int:
    n = 1 << int(np.floor(np.log2(max(fs / 40.0, 1))))
    return int(min(max(n, 1024), 65536))


class Channelizer:
    def __init__(self, fs: float, N: int | None = None, workers: int = 2):
        self.fs = float(fs)
        self.N = N or choose_fft_size(fs)
        self.P = self.N // 4 + 1                 # max filter length
        self.L = self.N - self.P + 1             # hop = 3N/4
        self.workers = workers
        self.hist = np.zeros(self.P - 1, dtype=np.complex64)
        self.block = 0                           # absolute block counter

    def process(self, x: np.ndarray):
        """Returns (X, first_block_index). X has shape (B, N)."""
        h = np.concatenate([self.hist, x.astype(np.complex64, copy=False)])
        B = (len(h) - (self.P - 1)) // self.L
        if B <= 0:
            self.hist = h
            return None, self.block
        # Overlapping FFT frames as a strided view of only the B frames we need. (sliding_window_view
        # builds a view of *every* offset first, whose nominal size overflows 32-bit systems.)
        frames = as_strided(h, shape=(B, self.N), strides=(self.L * h.strides[0], h.strides[0]), writeable=False)
        X = sfft.fft(frames, axis=1, workers=self.workers)
        self.hist = h[B * self.L:].copy()
        b0 = self.block
        self.block += B
        return X.astype(np.complex64, copy=False), b0


class ChannelTap:
    """Extracts one decimated channel from the channelizer's spectra."""

    def __init__(self, chan: Channelizer, offset_hz: float, decim: int, half_bw: float):
        self.chan = chan
        N = chan.N
        D = int(decim)
        assert N % D == 0 and (chan.P - 1) % D == 0 and chan.L % D == 0
        self.D, self.M = D, N // D
        self.fs_out = chan.fs / D
        self.k = int(round(offset_hz / chan.fs * N))
        self.residual = offset_hz - self.k * chan.fs / N
        rel = np.fft.ifftshift(np.arange(-self.M // 2, self.M // 2))
        self.idx = (self.k + rel) % N
        # channel (anti-alias) filter, designed with the maximum overlap-save length
        cutoff = min(half_bw, 0.46 * self.fs_out)
        taps = signal.firwin(chan.P, cutoff, window=("kaiser", 9.0), fs=chan.fs)
        Hfull = np.fft.fft(taps, N)
        self.H = (Hfull[rel % N] / D).astype(np.complex64)
        self.discard = (chan.P - 1) // D
        self.keep = chan.L // D
        self.step = np.exp(-2j * np.pi * self.k * chan.L / N)   # per-block phase advance
        self.phase_dphi = -2 * np.pi * self.residual / self.fs_out
        self.phase = 0.0

    def process(self, X: np.ndarray, b0: int) -> np.ndarray:
        Y = X[:, self.idx] * self.H
        y = sfft.ifft(Y, axis=1, workers=self.chan.workers)[:, self.discard:self.discard + self.keep]
        B = y.shape[0]
        corr = self.step ** (np.arange(b0, b0 + B) % 4)
        y = (y * corr[:, None]).reshape(-1)
        if self.phase_dphi != 0.0:
            ph = self.phase + self.phase_dphi * np.arange(len(y))
            self.phase = float((self.phase + self.phase_dphi * len(y)) % (2 * np.pi))
            y = y * np.exp(1j * ph)
        return y.astype(np.complex64, copy=False)


def pick_decimation(chan: Channelizer, min_rate: float) -> int:
    D = 1
    while (D * 2) <= (chan.P - 1) and chan.fs / (D * 2) >= min_rate and chan.L % (D * 2) == 0:
        D *= 2
    return D
