"""Audio-rate processing: AGC, spectral noise reduction + auto-notch, CTCSS detection."""
from __future__ import annotations

import numpy as np
from scipy import signal

AGC_PRESETS = {  # attack is instant (look-ahead); decay in dB/s, hang in s
    "fast": (60.0, 0.05),
    "med": (20.0, 0.25),
    "slow": (8.0, 0.8),
}

CTCSS_TONES = [67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0,
               103.5, 107.2, 110.9, 114.8, 118.8, 123.0, 127.3, 131.8, 136.5, 141.3, 146.2,
               150.0, 151.4, 156.7, 159.8, 162.2, 165.5, 167.9, 171.3, 173.8, 177.3, 179.9,
               183.5, 186.2, 189.9, 192.8, 196.6, 199.5, 203.5, 206.5, 210.7, 218.1, 225.7,
               229.1, 233.6, 241.8, 250.3, 254.1]


class AGC:
    """Chunked peak AGC with one chunk of look-ahead so attacks never clip."""

    def __init__(self, fs: float, mode: str = "med", target: float = 0.3, max_gain_db: float = 70.0):
        self.fs = fs
        self.chunk = max(16, int(fs * 0.004))
        self.target = target
        self.max_gain = 10 ** (max_gain_db / 20)
        self.gain = 1.0
        self.hang = 0
        self.buf = np.zeros(0, np.float32)
        self.delay = np.zeros(self.chunk, np.float32)
        self.set_mode(mode)

    def set_mode(self, mode: str):
        self.mode = mode
        if mode in AGC_PRESETS:
            decay_db, hang_s = AGC_PRESETS[mode]
            self.decay = 10 ** (decay_db * self.chunk / self.fs / 20)
            self.hang_chunks = int(hang_s * self.fs / self.chunk)

    def process(self, x: np.ndarray, manual_gain: float = 1.0) -> np.ndarray:
        if self.mode not in AGC_PRESETS:
            return x * manual_gain
        x = np.concatenate([self.buf, x])
        n = len(x) // self.chunk * self.chunk
        self.buf = x[n:]
        if n == 0:
            return x[:0]
        blocks = x[:n].reshape(-1, self.chunk)
        peaks = np.abs(blocks).max(axis=1) + 1e-9
        gains = np.empty(len(peaks) + 1, np.float32)
        gains[0] = g = self.gain
        for i, p in enumerate(peaks):
            want = min(self.target / p, self.max_gain)
            if want < g:
                g = want
                self.hang = self.hang_chunks
            elif self.hang > 0:
                self.hang -= 1
            else:
                g = min(g * self.decay, want)
            gains[i + 1] = g
        self.gain = g
        # apply gain ramp to the *previous* chunk stream (look-ahead by one chunk)
        delayed = np.concatenate([self.delay, x[:n]])[:n].reshape(-1, self.chunk)
        self.delay = x[n - self.chunk:n].copy()
        g0 = np.minimum(gains[:-1], gains[1:])
        g1 = np.minimum(gains[1:], np.append(gains[2:], gains[-1]))
        ramp = np.linspace(0, 1, self.chunk, endpoint=False, dtype=np.float32)
        gm = g0[:, None] + (g1 - g0)[:, None] * ramp[None, :]
        return (delayed * gm).reshape(-1)


class SpectralNR:
    """STFT noise reduction (minimum-statistics + Wiener-style gain) with an
    automatic notch that removes steady carriers/heterodynes."""

    def __init__(self, fs: float, frame: int | None = None):
        self.fs = fs
        self.frame = frame or (256 if fs <= 16000 else 512)
        self.hop = self.frame // 2
        self.win = np.sqrt(np.hanning(self.frame + 1)[:-1]).astype(np.float32)
        nb = self.frame // 2 + 1
        self.S = np.full(nb, 1e-6)
        self.Nz = np.full(nb, 1e-6)
        self.G = np.ones(nb)
        self.A = np.full(nb, 1e-9)
        self.inbuf = np.zeros(self.frame - self.hop, np.float32)
        self.olap = np.zeros(self.hop, np.float32)
        self.strength = 0.5
        self.nr = True
        self.autonotch = False
        self.frames_seen = 0

    def process(self, x: np.ndarray) -> np.ndarray:
        if not (self.nr or self.autonotch):
            return x
        buf = np.concatenate([self.inbuf, x])
        nfr = (len(buf) - (self.frame - self.hop)) // self.hop
        if nfr <= 0:
            self.inbuf = buf
            return np.zeros(0, np.float32)
        out = np.empty(nfr * self.hop, np.float32)
        alpha = 1.0 + 2.5 * self.strength
        floor = 0.35 - 0.27 * self.strength
        for i in range(nfr):
            seg = buf[i * self.hop:i * self.hop + self.frame] * self.win
            X = np.fft.rfft(seg)
            P = (X.real ** 2 + X.imag ** 2)
            self.S = 0.75 * self.S + 0.25 * P
            G = np.ones_like(self.S)
            if self.nr:
                self.Nz = np.where(self.S < self.Nz, self.S, self.Nz * 1.004)
                if self.frames_seen < 20:
                    self.Nz = np.minimum(self.Nz, self.S) if self.frames_seen else self.S.copy()
                g = np.maximum(1.0 - alpha * self.Nz / (self.S + 1e-12), floor)
                self.G = 0.55 * self.G + 0.45 * g
                G = self.G.copy()
            if self.autonotch:
                self.A = 0.97 * self.A + 0.03 * P
                ref = signal.medfilt(self.A, 15) + 1e-12
                hit = self.A > 25.0 * ref
                if hit.any():
                    hit = hit | np.roll(hit, 1) | np.roll(hit, -1)
                    G = np.where(hit, G * 0.03, G)
            self.frames_seen += 1
            y = np.fft.irfft(X * G, self.frame).astype(np.float32) * self.win
            out[i * self.hop:(i + 1) * self.hop] = y[:self.hop] + self.olap
            self.olap = y[self.hop:]
        self.inbuf = buf[nfr * self.hop:]
        return out


class CTCSSDetector:
    """Finds the sub-audible tone on an FM signal from the raw discriminator audio."""

    def __init__(self, fs: float):
        self.fs = fs
        self.win_len = int(fs * 1.5)
        self.buf = np.zeros(0, np.float32)
        self.since = 0
        self.lp = signal.butter(4, 300, "low", fs=fs, output="sos")
        self.zi = signal.sosfilt_zi(self.lp) * 0
        self.tone = None
        self.hits = 0

    def process(self, x: np.ndarray, active: bool):
        if not active:
            self.buf = np.zeros(0, np.float32)
            self.hits = 0
            return self.tone
        y, self.zi = signal.sosfilt(self.lp, x, zi=self.zi)
        self.buf = np.concatenate([self.buf, y.astype(np.float32)])[-self.win_len:]
        self.since += len(x)
        if len(self.buf) < self.win_len or self.since < self.fs * 0.5:
            return self.tone
        self.since = 0
        seg = self.buf * np.hanning(len(self.buf))
        nfft = 1 << 17
        S = np.abs(np.fft.rfft(seg, nfft))
        f = np.fft.rfftfreq(nfft, 1 / self.fs)
        band = (f > 60) & (f < 260)
        sb, fb = S[band], f[band]
        i = int(np.argmax(sb))
        if sb[i] > 6.0 * np.median(sb):
            fpk = fb[i]
            best = min(CTCSS_TONES, key=lambda t: abs(t - fpk))
            if abs(best - fpk) < 1.2:
                self.hits += 1
                if self.hits >= 2:
                    self.tone = best
                return self.tone
        self.hits = 0
        return self.tone

    def reset(self):
        self.tone = None
        self.hits = 0
