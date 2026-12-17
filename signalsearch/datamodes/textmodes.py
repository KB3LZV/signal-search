"""Text modes decoded directly in Signal Search's DSP: PSK31 (BPSK, varicode) and RTTY (Baudot).

Both work on the receiver's complex baseband: tune the receiver onto the middle of the signal
(PSK31: the carrier; RTTY: halfway between mark and space). Small tuning errors are tracked
automatically (AFC). Character tables are the standard ones, as used by fldigi.
"""
from __future__ import annotations

import numpy as np
from scipy import signal

from ..dsp.filters import FIR, Rational

VARICODE = (
    '1010101011', '1011011011', '1011101101', '1101110111', '1011101011', '1101011111', '1011101111', '1011111101',
    '1011111111', '11101111', '11101', '1101101111', '1011011101', '11111', '1101110101', '1110101011',
    '1011110111', '1011110101', '1110101101', '1110101111', '1101011011', '1101101011', '1101101101', '1101010111',
    '1101111011', '1101111101', '1110110111', '1101010101', '1101011101', '1110111011', '1011111011', '1101111111',
    '1', '111111111', '101011111', '111110101', '111011011', '1011010101', '1010111011', '101111111',
    '11111011', '11110111', '101101111', '111011111', '1110101', '110101', '1010111', '110101111',
    '10110111', '10111101', '11101101', '11111111', '101110111', '101011011', '101101011', '110101101',
    '110101011', '110110111', '11110101', '110111101', '111101101', '1010101', '111010111', '1010101111',
    '1010111101', '1111101', '11101011', '10101101', '10110101', '1110111', '11011011', '11111101',
    '101010101', '1111111', '111111101', '101111101', '11010111', '10111011', '11011101', '10101011',
    '11010101', '111011101', '10101111', '1101111', '1101101', '101010111', '110110101', '101011101',
    '101110101', '101111011', '1010101101', '111110111', '111101111', '111111011', '1010111111', '101101101',
    '1011011111', '1011', '1011111', '101111', '101101', '11', '111101', '1011011',
    '101011', '1101', '111101011', '10111111', '11011', '111011', '1111', '111',
    '111111', '110111111', '10101', '10111', '101', '110111', '1111011', '1101011',
    '11011111', '1011101', '111010101', '1010110111', '110111011', '1010110101', '1011010111', '1110110101',
)
VARI_DECODE = {code: chr(i) for i, code in enumerate(VARICODE)}

LETTERS = "\x00E\nA SIU\rDRJNFCKTZLWHYPQOBG\x0eMXV\x0f"      # \x0e = FIGS, \x0f = LTRS
FIGURES = "\x003\n- \x0787\r$4',!:(5\")2#6019?&\x0e./;\x0f"


def _clean(ch: str) -> str:
    if ch in "\r\x00":
        return ""
    if ch == "\n" or ch.isprintable():
        return ch
    return ""


class PSK31:
    """BPSK31 receiver: AFC on the squared carrier, symbol timing from the amplitude envelope,
    differential decision, varicode framing."""
    baud = 31.25

    def __init__(self, fs_in: float):
        self.fs = 1000.0
        self.sps = int(self.fs / self.baud)                 # 32 samples per symbol
        self.rs = Rational.for_rates(fs_in, self.fs)
        self.pre = FIR(signal.firwin(65, 85, fs=self.fs).astype(np.float32))      # capture range
        self.lp = FIR(signal.firwin(129, 25, fs=self.fs).astype(np.float32))      # ~matched to 31.25 Bd
        self.phase = 0.0
        self.freq = 0.0                                     # AFC estimate (Hz)
        self.env = np.zeros(self.sps)
        self.buf = np.zeros(0, np.complex64)
        self.cnt = 0                                        # running sample counter
        self.target = 0                                     # symbol-centre offset within a symbol
        self.since = 0                                      # samples since the last decision
        self.prev = 0j
        self.bits = ""
        self.quality = 0.0
        self.locked = False
        self.ring = np.zeros(0, np.complex64)

    def _acquire(self, x):
        """Coarse search: a BPSK signal squared is a single strong line at twice its offset."""
        self.ring = np.concatenate([self.ring, x])[-1024:]
        if len(self.ring) < 512:
            return
        z = self.ring ** 2
        n = 4096
        P = np.abs(np.fft.fftshift(np.fft.fft(z * np.hanning(len(z)), n))) ** 2
        f = (np.arange(n) - n // 2) * self.fs / n / 2           # already halved: offset in Hz
        band = np.abs(f) <= 50                                 # AFC capture range +-50 Hz
        Pb, fb = P[band], f[band]
        k = int(np.argmax(Pb))
        # refine the peak between bins
        if 0 < k < len(Pb) - 1:
            a, b, c = np.log(Pb[k - 1] + 1e-30), np.log(Pb[k] + 1e-30), np.log(Pb[k + 1] + 1e-30)
            d = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) != 0 else 0.0
        else:
            d = 0.0
        est = float(fb[k] + d * (fb[1] - fb[0]))
        self.quality = float(Pb[k] / (np.median(Pb) + 1e-20))
        self.locked = self.quality > 50                        # noise alone stays under ~20
        if self.locked:
            self.freq = est if abs(est - self.freq) > 3 else 0.6 * self.freq + 0.4 * est

    def process(self, iq: np.ndarray) -> str:
        x = self.rs.process(iq.astype(np.complex64))
        if not len(x):
            return ""
        x = self.pre.process(x)
        self._acquire(x)
        # move the signal to 0 Hz, then the narrow filter
        n = np.arange(len(x))
        ph = self.phase - 2 * np.pi * self.freq * n / self.fs
        self.phase = float((ph[-1] - 2 * np.pi * self.freq / self.fs) % (2 * np.pi))
        y = self.lp.process((x * np.exp(1j * ph)).astype(np.complex64))
        out = []
        sps = self.sps
        for s in y:
            k = self.cnt % sps
            self.env[k] = 0.96 * self.env[k] + 0.04 * abs(s)
            if k == 0:                                      # re-pick the sampling point once per symbol
                self.target = int(np.argmax(self.env))
            self.cnt += 1
            self.since += 1
            # sample each symbol where the envelope peaks (the symbol centre); never twice in half
            # a symbol, never skip one
            due = (k == self.target and self.since > sps // 2) or self.since >= sps + sps // 2
            if due:
                self.since = 0
                d = s * np.conj(self.prev)
                self.prev = s
                bit = "1" if d.real >= 0 else "0"
                self.bits += bit
                if self.bits.endswith("00"):
                    code = self.bits[:-2]
                    self.bits = ""
                    if code:
                        ch = VARI_DECODE.get(code)
                        if ch is not None and self.locked:
                            out.append(_clean(ch))
                elif len(self.bits) > 14:
                    self.bits = self.bits[-2:]
        return "".join(out)


class RTTY:
    """Asynchronous FSK receiver (default 45.45 baud, 170 Hz shift, 1.5 stop bits, US Baudot)."""

    def __init__(self, fs_in: float, baud: float = 45.45, shift: float = 170.0, reverse: bool = False):
        self.fs = 2000.0
        self.baud, self.shift, self.reverse = baud, shift, reverse
        self.spb = self.fs / baud
        self.rs = Rational.for_rates(fs_in, self.fs)
        self.lp = FIR(signal.firwin(101, shift / 2 + baud, fs=self.fs).astype(np.float32))
        self.post = FIR(signal.firwin(41, baud * 1.2, fs=self.fs).astype(np.float32))
        self.last = 0j
        self.state = "idle"
        self.count = 0.0
        self.bits = []
        self.figs = False
        self.unshift_on_space = True
        self.afc = 0.0
        self.locked = False
        self.ring = np.zeros(0, np.complex64)

    def process(self, iq: np.ndarray) -> str:
        x = self.rs.process(iq.astype(np.complex64))
        if not len(x):
            return ""
        x = self.lp.process(x)
        prev = np.concatenate([[self.last], x[:-1]])
        self.last = x[-1]
        f = np.angle(x * np.conj(prev)) * self.fs / (2 * np.pi)       # instantaneous frequency (Hz)
        f = self.post.process(f.astype(np.float32))
        self._lock_and_afc(x)
        v = (f - self.afc) * (-1 if self.reverse else 1)
        out = []
        for s in v:
            mark = s > 0
            if self.state == "idle":
                if not mark:                                   # start bit edge
                    self.state, self.count, self.bits = "start", 0.0, []
            else:
                self.count += 1
                if self.state == "start" and self.count >= self.spb * 0.5:
                    if mark:                                   # glitch, not a start bit
                        self.state = "idle"
                    else:
                        self.state, self.count = "data", -self.spb * 0.5
                elif self.state == "data" and self.count >= self.spb * 0.5:
                    self.count -= self.spb
                    self.bits.append(1 if mark else 0)
                    if len(self.bits) == 5:
                        self.state = "stop"
                elif self.state == "stop" and self.count >= self.spb * 0.5:
                    if mark and self.locked:
                        out.append(self._char(sum(b << i for i, b in enumerate(self.bits))))
                    self.state = "idle"
        return "".join(out)

    def _lock_and_afc(self, x):
        """Find the mark/space pair in the recent spectrum: sets the AFC centre and whether a signal is there."""
        self.ring = np.concatenate([self.ring, x])[-1024:]
        if len(self.ring) < 512:
            return
        n = 1024
        P = np.abs(np.fft.fftshift(np.fft.fft(self.ring * np.hanning(len(self.ring)), n))) ** 2
        f = (np.arange(n) - n // 2) * self.fs / n
        band = np.abs(f) <= self.shift / 2 + 2 * self.baud
        total = P[band].sum() + 1e-20
        w = max(4.0, self.baud * 0.6)
        best, best_c = 0.0, 0.0
        cum = np.concatenate([[0], np.cumsum(P)])
        def win(c):
            i0 = int(np.searchsorted(f, c - w)); i1 = int(np.searchsorted(f, c + w))
            return cum[i1] - cum[i0]
        for c in np.arange(-120.0, 120.1, 2.0):
            m, sp = win(c + self.shift / 2), win(c - self.shift / 2)
            score = min(m, sp)                     # both tones must be there
            if score > best:
                best, best_c, pm, ps = score, c, m, sp
        frac = (pm + ps) / total if best > 0 else 0.0
        self.locked = frac > 0.55 and best / total > 0.12
        if self.locked:
            self.afc = 0.7 * self.afc + 0.3 * best_c

    def _char(self, code: int) -> str:
        ch = (FIGURES if self.figs else LETTERS)[code]
        if ch == "\x0e":
            self.figs = True
            return ""
        if ch == "\x0f":
            self.figs = False
            return ""
        if ch == " " and self.unshift_on_space:
            self.figs = False
        return _clean(ch)


# ------------------------------------------------------------------ encoders (used by the self-tests)

def psk31_encode(text: str, fs: float, freq: float = 0.0, lead_s: float = 1.0) -> np.ndarray:
    bits = "0" * int(lead_s * 31.25)
    for ch in text:
        bits += VARICODE[ord(ch) & 127] + "00"
    bits += "0" * 32
    sps = int(round(fs / 31.25))
    sym, phase = [], 1.0
    for b in bits:
        if b == "0":
            phase = -phase
        sym.append(phase)
    sym = np.array(sym, np.float32)
    # raised-cosine amplitude shaping between symbols (phase reversals dip to zero)
    t = np.arange(sps) / sps
    out = np.empty(len(sym) * sps, np.float32)
    prev = sym[0]
    for i, s in enumerate(sym):
        w = 0.5 - 0.5 * np.cos(np.pi * t)       # 0 -> 1
        out[i * sps:(i + 1) * sps] = prev * (1 - w) + s * w
        prev = s
    n = np.arange(len(out))
    return (out * np.exp(2j * np.pi * freq * n / fs)).astype(np.complex64)


def rtty_encode(text: str, fs: float, baud=45.45, shift=170.0, freq=0.0, lead_s=1.0) -> np.ndarray:
    codes = []
    figs = False
    for ch in text.upper():
        if ch in LETTERS and ch not in "\x0e\x0f":
            if figs and ch != " ":
                codes.append(31)
                figs = False
            codes.append(LETTERS.index(ch))
        elif ch in FIGURES:
            if not figs:
                codes.append(27)
                figs = True
            codes.append(FIGURES.index(ch))
        if ch == " ":
            figs = False                 # receivers unshift on space, so re-send FIGS after it
    bits = [1] * int(lead_s * baud)
    for c in [31, 31] + codes + [31]:
        bits += [0] + [(c >> i) & 1 for i in range(5)] + [1, 1]
    bits += [1] * 10
    spb = fs / baud
    n = int(len(bits) * spb)
    idx = (np.arange(n) / spb).astype(int)
    fdev = np.where(np.array(bits)[idx] == 1, shift / 2, -shift / 2) + freq
    ph = 2 * np.pi * np.cumsum(fdev) / fs
    return np.exp(1j * ph).astype(np.complex64)


class TextDecoder:
    """Runs PSK31 or RTTY inside the DSP thread and hands decoded text out a few times a second."""

    def __init__(self, vfo, mode: str, on_text):
        self.vfo, self.mode, self.on_text = vfo, mode, on_text
        self.dec = None
        self.fs = None
        self.pending = ""
        self.t_flush = 0.0
        self.running = True
        self.info = dict(mode=mode, chars=0)

    def _make(self, fs):
        v = self.vfo
        if self.mode == "PSK31":
            return PSK31(fs)
        return RTTY(fs, baud=v.rtty_baud, shift=v.rtty_shift, reverse=v.rtty_reverse)

    def feed_iq(self, iq):
        import time
        fs = getattr(self.vfo, "fsd", None)
        if not fs or not len(iq):
            return
        if self.dec is None or fs != self.fs:
            self.dec, self.fs = self._make(fs), fs
        txt = self.dec.process(iq)
        if txt:
            self.pending += txt
            self.info["chars"] += len(txt)
        now = time.time()
        if self.pending and now - self.t_flush > 0.25:
            self.t_flush = now
            if isinstance(self.dec, PSK31):
                self.info["afc"] = round(self.dec.freq, 1)
            else:
                self.info["afc"] = round(self.dec.afc, 1)
            out, self.pending = self.pending, ""
            self.on_text(self.vfo, out, self.info)

    def stop(self):
        self.running = False
