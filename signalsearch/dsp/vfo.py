"""A receiver (VFO): channel extraction, demodulation and the audio chain."""
from __future__ import annotations

import threading
import time

import numpy as np
from scipy import signal as sps

from .audio import AGC, CTCSSDetector, SpectralNR
from .channelizer import ChannelTap, pick_decimation
from .filters import FIR, SOS, DCBlock, Notch, OnePole, Rational, bandpass_taps

# mode -> defaults
MODES = {
    "AM":    dict(lo=-4500, hi=4500, rate=12000, if_min=16000, agc="med"),
    "SAM":   dict(lo=-4500, hi=4500, rate=12000, if_min=16000, agc="med"),
    "USB":   dict(lo=100, hi=2800, rate=12000, if_min=8000, agc="med"),
    "LSB":   dict(lo=-2800, hi=-100, rate=12000, if_min=8000, agc="med"),
    "CW":    dict(lo=450, hi=950, rate=12000, if_min=8000, agc="fast"),
    "NFM":   dict(lo=-6250, hi=6250, rate=12000, if_min=24000, agc="off"),
    "WFM":   dict(lo=-100000, hi=100000, rate=32000, if_min=200000, agc="off"),
    # digital voice: NFM discriminator into an external decoder
    "DMR":   dict(lo=-6250, hi=6250, rate=12000, if_min=24000, agc="off", digital="dsd"),
    "P25":   dict(lo=-6250, hi=6250, rate=12000, if_min=24000, agc="off", digital="dsd"),
    "YSF":   dict(lo=-6250, hi=6250, rate=12000, if_min=24000, agc="off", digital="dsd"),
    "NXDN":  dict(lo=-3500, hi=3500, rate=12000, if_min=24000, agc="off", digital="dsd"),
    "NXDN96": dict(lo=-6250, hi=6250, rate=12000, if_min=24000, agc="off", digital="dsd"),
    "DSTAR": dict(lo=-6250, hi=6250, rate=12000, if_min=24000, agc="off", digital="dsd"),
    "DIGAUTO": dict(lo=-6250, hi=6250, rate=12000, if_min=24000, agc="off", digital="dsd"),
    "FREEDV": dict(lo=100, hi=3000, rate=12000, if_min=8000, agc="off", digital="freedv"),
    # data modes
    "APRS":  dict(lo=-6250, hi=6250, rate=12000, if_min=24000, agc="off", digital="aprs"),
    "FT8":   dict(lo=50, hi=3150, rate=12000, if_min=8000, agc="slow", digital="wsjt"),
    "FT4":   dict(lo=50, hi=3150, rate=12000, if_min=8000, agc="slow", digital="wsjt"),
    "JT65":  dict(lo=50, hi=3150, rate=12000, if_min=8000, agc="slow", digital="wsjt"),
    "JT9":   dict(lo=50, hi=3150, rate=12000, if_min=8000, agc="slow", digital="wsjt"),
    "WSPR":  dict(lo=1300, hi=1700, rate=12000, if_min=8000, agc="slow", digital="wsjt"),
    "JS8":   dict(lo=50, hi=3150, rate=12000, if_min=8000, agc="slow", digital="wsjt"),
    "PSK31": dict(lo=-150, hi=150, rate=12000, if_min=4000, agc="slow", digital="text"),
    "RTTY":  dict(lo=-200, hi=200, rate=12000, if_min=4000, agc="slow", digital="text"),
    # aircraft and ships, decoded on one or more channels inside the span (AM / NFM to listen)
    "ACARS": dict(lo=-4500, hi=4500, rate=12000, if_min=16000, agc="med", digital="acars"),
    "AIS":   dict(lo=-12500, hi=12500, rate=12000, if_min=48000, agc="off", digital="ais"),
    # Inmarsat on L-band through SatDump (the channel you click is streamed to it)
    "STDC":    dict(lo=-2500, hi=2500, rate=12000, if_min=12000, agc="slow", digital="satdump"),
    "AERO6":   dict(lo=-1200, hi=1200, rate=12000, if_min=8000, agc="slow", digital="satdump"),
    "AERO12":  dict(lo=-1800, hi=1800, rate=12000, if_min=8000, agc="slow", digital="satdump"),
    "AERO105": dict(lo=-9000, hi=9000, rate=12000, if_min=24000, agc="slow", digital="satdump"),
}
MULTI_KINDS = ("acars", "ais")
DATA_KINDS = ("aprs", "wsjt", "text")
TEXT_TONE = 1000.0      # PSK31 / RTTY are played back centred on this audio pitch
CW_PITCH = 700.0


class VFO:
    _next = 1

    def __init__(self, engine, freq: float, mode: str = "NFM", owner: str | None = None, name: str = ""):
        self.id = VFO._next
        VFO._next += 1
        self.engine = engine
        self.owner = owner
        self.name = name
        self.lock = threading.RLock()
        self.freq = float(freq)
        self.mode = mode if mode in MODES else "NFM"
        d = MODES[self.mode]
        self.lo, self.hi = d["lo"], d["hi"]
        self.agc_mode = d["agc"]
        self.squelch = -150.0      # dBFS, -150 = open
        self.squelch_auto = False
        self.nr = False
        self.nr_strength = 0.5
        self.autonotch = False
        self.notch_hz = 0.0
        self.deemph = True
        self.ctcss_filter = True
        self.volume = 1.0
        self.muted = False
        self.freedv_mode = "700D"
        self.rtty_baud, self.rtty_shift, self.rtty_reverse = 45.45, 170.0, False
        self._feed_rms = 0.0
        self.channels = []          # ACARS / AIS: every channel decoded by this receiver (Hz)
        self.subs = []
        self.recording = None
        self.decoder = None
        self.level_db = -150.0
        self.noise_db = -150.0
        self.sq_open = True
        self.out_of_band = False
        self.ctcss = None
        self.last_activity = 0.0
        self.dirty = True
        self.audio_rate = d["rate"]
        self.taps = None
        self.dec_buf = np.zeros(0, np.float32)
        self.dec_info = {}

    # ---- configuration -------------------------------------------------
    def to_dict(self):
        return dict(id=self.id, owner=self.owner, name=self.name, freq=self.freq, mode=self.mode,
                    lo=self.lo, hi=self.hi, agc=self.agc_mode, squelch=self.squelch,
                    squelch_auto=self.squelch_auto, nr=self.nr, nr_strength=self.nr_strength,
                    autonotch=self.autonotch, notch_hz=self.notch_hz, deemph=self.deemph,
                    ctcss_filter=self.ctcss_filter, volume=self.volume, muted=self.muted,
                    freedv_mode=self.freedv_mode, rtty_baud=self.rtty_baud, rtty_shift=self.rtty_shift,
                    rtty_reverse=self.rtty_reverse, channels=self.channels,
                    subs=[f for f, _, _ in self.subs], recording=bool(self.recording),
                    audio_rate=self.audio_rate)

    def update(self, **kw):
        with self.lock:
            rebuild = False
            if "mode" in kw and kw["mode"] in MODES and kw["mode"] != self.mode:
                self.mode = kw["mode"]
                d = MODES[self.mode]
                self.lo, self.hi, self.agc_mode = d["lo"], d["hi"], d["agc"]
                rebuild = True
            for k in ("lo", "hi"):
                if k in kw and kw[k] is not None:
                    setattr(self, k, float(kw[k]))
                    rebuild = True
            if "freq" in kw:
                self.freq = float(kw["freq"])
                rebuild = True
            for k in ("rtty_baud", "rtty_shift"):
                if k in kw and kw[k] is not None:
                    setattr(self, k, float(kw[k]))
            if "rtty_reverse" in kw:
                self.rtty_reverse = bool(kw["rtty_reverse"])
            if self.mode == "RTTY" and ("rtty_shift" in kw or "mode" in kw) and "lo" not in kw:
                half = self.rtty_shift / 2 + max(30.0, self.rtty_baud)
                self.lo, self.hi = -half, half
                rebuild = True
            if "channels" in kw and kw["channels"] is not None:
                self.channels = [float(f) for f in kw["channels"]][:16]
                rebuild = True
            if "freedv_mode" in kw:
                self.freedv_mode = str(kw["freedv_mode"])
                rebuild = True
            for k in ("squelch", "nr_strength", "notch_hz", "volume"):
                if k in kw:
                    setattr(self, k, float(kw[k]))
            for k in ("squelch_auto", "nr", "autonotch", "deemph", "ctcss_filter", "muted"):
                if k in kw:
                    setattr(self, k, bool(kw[k]))
            if "agc" in kw:
                self.agc_mode = str(kw["agc"])
            if "name" in kw:
                self.name = str(kw["name"])[:40]
            if rebuild or "notch_hz" in kw:
                self.dirty = True
            if self.chain_ok():
                self.agc.set_mode(self.agc_mode)
                self.nrp.nr = self.nr
                self.nrp.autonotch = self.autonotch
                self.nrp.strength = self.nr_strength

    def chain_ok(self):
        return getattr(self, "agc", None) is not None and not self.dirty

    # ---- DSP -------------------------------------------------------------
    def _build(self, chan, center):
        d = MODES[self.mode]
        span = max(abs(self.lo), abs(self.hi))
        if self.mode == "CW":
            span = max(abs(self.lo), abs(self.hi))
        if_min = max(d["if_min"], 2.6 * span)
        D = pick_decimation(chan, if_min)
        offset = self.freq - center
        self.out_of_band = abs(offset) + span > chan.fs / 2 * 0.98
        self.tap = ChannelTap(chan, offset, D, half_bw=span * 1.08 + 200)
        fsd = self.tap.fs_out
        self.fsd = fsd
        self.audio_rate = d["rate"]
        narrow = self.mode in ("AM", "SAM", "USB", "LSB", "CW", "FREEDV") or d.get("digital") in ("wsjt", "text", "acars", "satdump") or (
            self.mode == "NFM" and span < 0.4 * fsd)
        self.iff = FIR(bandpass_taps(self.lo, self.hi, fsd)) if narrow else None
        self.dc = DCBlock(0.9995)
        self.last = np.complex64(0)
        out_rate = {"dsd": 48000, "aprs": 48000, "freedv": 8000}.get(d.get("digital"), self.audio_rate)
        self.rs = Rational.for_rates(fsd, out_rate)
        self.rs_out_rate = out_rate
        self.rs_listen = Rational.for_rates(out_rate, self.audio_rate) if d.get("digital") == "aprs" else None
        self.tone_ph = 0.0
        self._build_subs(chan, center, d.get("digital"))
        self.deem = OnePole(75e-6, fsd) if self.mode == "WFM" else None
        self.hpf = SOS(sps.butter(4, 280, "high", fs=self.audio_rate, output="sos")) \
            if self.mode == "NFM" else None
        self.agc = AGC(self.audio_rate, self.agc_mode)
        self.nrp = SpectralNR(self.audio_rate)
        self.nrp.nr, self.nrp.autonotch, self.nrp.strength = self.nr, self.autonotch, self.nr_strength
        self.notch = Notch(self.notch_hz, self.audio_rate) if 0 < self.notch_hz < self.audio_rate / 2 else None
        self.ctcss_det = CTCSSDetector(self.audio_rate) if self.mode == "NFM" else None
        self.sam_phase, self.sam_freq = 0.0, 0.0
        self.gate = 0.0
        self.dirty = False
        self.engine.on_vfo_rebuilt(self)

    def _build_subs(self, chan, center, dig):
        self.subs = []
        if dig not in MULTI_KINDS:
            return
        from ..datamodes.acars import ACARSChannel
        from ..datamodes.ais import AISChannel
        for f in (self.channels or [self.freq]):
            off = f - center
            half = 12500.0 if dig == "ais" else 5000.0
            if abs(off) + half > chan.fs / 2 * 0.97:
                continue
            D = pick_decimation(chan, 50000.0 if dig == "ais" else 20000.0)
            tap = ChannelTap(chan, off, D, half_bw=half)
            if dig == "ais":
                dec = AISChannel(tap.fs_out, "A" if abs(f - 161.975e6) < 1e3 else "B" if abs(f - 162.025e6) < 1e3 else "?")
            else:
                dec = ACARSChannel(tap.fs_out, f)
            self.subs.append((f, tap, dec))

    def process(self, X, b0, chan, center):
        with self.lock:
            if self.dirty or getattr(self, "tap", None) is None or self.tap.chan is not chan:
                self._build(chan, center)
            if self.out_of_band:
                self.level_db = -150.0
                return None
            if self.subs:
                kind = MODES[self.mode].get("digital")
                for f, tap, dec in self.subs:
                    for m in dec.process(tap.process(X, b0)):
                        self.engine.on_datamsg(self, kind, m)
            iq = self.tap.process(X, b0)
            if self.iff is not None:
                iq = self.iff.process(iq)
            p = float(np.mean(iq.real ** 2 + iq.imag ** 2)) + 1e-20
            self.level_db = 10 * np.log10(p)
            # noise floor tracker for auto squelch / SNR
            if self.noise_db <= -149 or self.level_db < self.noise_db:
                self.noise_db = self.level_db
            else:
                self.noise_db += min(0.2, 0.01 * (self.level_db - self.noise_db))
            thr = self.noise_db + 8.0 if self.squelch_auto else self.squelch
            hyst = 2.0 if self.sq_open else 0.0
            self.sq_open = self.level_db >= thr - hyst
            if self.sq_open:
                self.last_activity = time.time()
            audio = self._demod(iq)
            return self._post(audio)

    def _demod(self, iq):
        m = self.mode
        fsd = self.fsd
        dig = MODES[m].get("digital")
        if dig in ("text", "satdump"):
            # native PSK31/RTTY decoder works on the complex baseband; the ear gets it at TEXT_TONE Hz
            if self.decoder is not None:
                self.decoder.feed_iq(iq)
            n = np.arange(len(iq))
            w = 2 * np.pi * TEXT_TONE / fsd
            sh = (iq * np.exp(1j * (self.tone_ph + w * n))).real.astype(np.float32)
            self.tone_ph = float((self.tone_ph + w * len(iq)) % (2 * np.pi))
            return self.rs.process(sh)
        if m in ("NFM", "WFM") or dig in ("dsd", "aprs", "ais"):
            prev = np.concatenate([[self.last], iq[:-1]])
            self.last = iq[-1] if len(iq) else self.last
            dph = np.angle(iq * np.conj(prev)).astype(np.float32)
            hz = dph * (fsd / (2 * np.pi))
            if m == "WFM":
                a = hz / 75000.0
                if self.deemph:
                    a = self.deem.process(a)
                return self.rs.process(a)
            if dig == "dsd":
                return self.rs.process(hz / max(self.hi, 3000.0))
            return self.rs.process(hz / 5000.0)
        if m == "AM" or dig == "acars":
            return self.rs.process(self.dc.process(np.abs(iq).astype(np.float32)))
        if m == "SAM":
            # simple synchronous AM: carrier phase from a smoothed PLL on the block
            ph = np.unwrap(np.angle(iq))
            n = np.arange(len(iq))
            if len(iq) > 8:
                k = np.polyfit(n, ph, 1)
                ref = np.polyval(k, n)
            else:
                ref = ph
            base = (iq * np.exp(-1j * ref)).real.astype(np.float32)
            return self.rs.process(self.dc.process(base))
        # USB / LSB / CW / FREEDV: filtered complex baseband -> real
        return self.rs.process(iq.real.astype(np.float32))

    def _post(self, a):
        d = MODES[self.mode]
        dig = d.get("digital")
        if dig == "aprs":
            # Dire Wolf gets every sample (it has its own carrier detect); the ear gets squelched NFM
            if self.decoder is not None:
                self.decoder.feed(a)
            return self.gate_audio(self.rs_listen.process(a))
        if dig == "wsjt":
            # the slot decoder gets unprocessed audio at a steady level, never squelched
            if self.decoder is not None and len(a):
                r = float(np.sqrt(np.mean(a * a))) + 1e-9
                self._feed_rms = r if self._feed_rms == 0 else 0.995 * self._feed_rms + 0.005 * r
                self.decoder.feed(np.clip(a * (0.08 / self._feed_rms), -1, 1))
            return self.gate_audio(self.agc.process(a))
        if dig in ("text", "satdump"):
            return self.gate_audio(self.agc.process(a))
        if dig in MULTI_KINDS:
            dig = None
        if dig:
            # feed the external decoder; decoded audio is mixed in by the decoder callback
            if self.decoder is not None and self.sq_open:
                self.decoder.feed(a)
            n = int(round(len(a) * self.audio_rate / self.rs_out_rate))
            out = np.zeros(n, np.float32)
            k = min(n, len(self.dec_buf))
            if k:
                out[:k] = self.dec_buf[:k]
                self.dec_buf = self.dec_buf[k:]
            return (out * (0.0 if self.muted else self.volume)).astype(np.float32)
        if self.ctcss_det is not None:
            self.ctcss = self.ctcss_det.process(a, self.sq_open)
            if not self.sq_open:
                self.ctcss_det.reset()
                self.ctcss = None
        if self.hpf is not None and self.ctcss_filter:
            a = self.hpf.process(a)
        if self.notch is not None:
            a = self.notch.process(a)
        a = self.nrp.process(a)
        a = self.agc.process(a)
        return self.gate_audio(a)

    def push_decoded(self, a: np.ndarray):
        """Called from a decoder thread with audio at self.audio_rate."""
        with self.lock:
            self.dec_buf = np.concatenate([self.dec_buf, a.astype(np.float32)])[-int(self.audio_rate * 1.5):]
            self.last_activity = time.time()

    def gate_audio(self, a):
        target = 1.0 if self.sq_open else 0.0
        if len(a) == 0:
            return a
        ramp = np.linspace(self.gate, target, len(a), dtype=np.float32) if self.gate != target else self.gate
        self.gate = target
        a = a * ramp * (0.0 if self.muted else self.volume)
        return np.tanh(a * 1.2).astype(np.float32)
