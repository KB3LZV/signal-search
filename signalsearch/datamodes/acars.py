"""ACARS (aircraft datalink on VHF AM) decoded inside Signal Search.

ACARS is 2400 bit/s MSK (1200/2400 Hz tones) on an AM carrier, on channels around 129-137 MHz
(131.550 is the main one in North America, 131.725 in Europe). The demodulator is a Python port of
acarsdec's (Thierry Leconte, GPL): a 1800 Hz carrier-tracking loop, a half-cosine matched filter and
I/Q bit alternation. Each 8-bit character is sent LSB first with odd parity; a block runs
SYN SYN SOH mode address ack label block-id STX ... ETX/ETB, then a CRC-16 that must come out zero.
"""
from __future__ import annotations

import math
import time

import numpy as np
from scipy import signal

from ..dsp.filters import FIR, Rational

INTRATE = 12500.0
FLEN = int(INTRATE / 1200) + 1
MFLTOVER = 12
FLENO = FLEN * MFLTOVER + 1
_H = np.cos(2 * np.pi * 600.0 / INTRATE / MFLTOVER * (np.arange(FLENO) - (FLENO - 1) / 2)).clip(0, None)
PLLG, PLLC = 38e-4, 0.52

SYN, SOH, STX, ETX, ETB, DEL = 0x16, 0x01, 0x02, 0x83, 0x97, 0x7F

# common channels (MHz)
CHANNELS_NA = [131.550, 130.025, 129.125, 130.450, 131.125, 136.700, 136.750, 136.800]
CHANNELS_EU = [131.725, 131.525, 131.825, 131.850, 136.900]


def _crc_table():
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0x8408 if c & 1 else c >> 1
        t.append(c)
    return t


_CRC = _crc_table()


def crc16(data) -> int:
    crc = 0
    for b in data:
        crc = (crc >> 8) ^ _CRC[(crc ^ b) & 0xFF]
    return crc


def odd(b) -> bool:
    return bin(b).count("1") & 1 == 1


LABELS = {"_d": "No info (keep-alive)", "Q0": "Link test", "H1": "Message to/from terminal", "SA": "Media advisory",
          "5Z": "Airline designated", "80": "Position / free text", "B9": "General message", "QA": "Out (gate)",
          "QB": "Off (takeoff)", "QC": "On (landing)", "QD": "In (gate)", "QF": "Off / destination", "Q5": "Arrival delay",
          "10": "Free text", "12": "Free text", "15": "Position report", "16": "Position report", "20": "Position report",
          "21": "Position report", "22": "Position report", "26": "Position report", "44": "Position report",
          "4N": "Position report", "H2": "Meteorological report", "RA": "Uplink to terminal", "C1": "Uplink to cabin",
          "54": "Voice go-ahead", "5U": "Weather request", "2Z": "Progress report"}


def parse_block(txt: bytes, crc_ok=True, freq=None, level=None) -> dict | None:
    """Fields of an error-free ACARS block (parity bits already removed)."""
    if len(txt) < 13:
        return None
    s = txt.decode("latin-1")
    mode, addr, ack, label, bid, stx = s[0], s[1:8], s[8], s[9:11], s[11], s[12]
    m = dict(mode=mode, reg=addr.replace(".", "").strip(), ack="" if ack == "\x15" else ack,
             label=label.replace("\x7f", "d"), block=bid, freq=freq, level=level, t=time.time())
    m["label_text"] = LABELS.get(m["label"], "")
    body = s[13:-1] if len(s) > 13 else ""
    downlink = "0" <= bid <= "9"
    m["downlink"] = downlink
    if stx == "\x02" and downlink and len(body) >= 10:
        m["msgno"], m["flight"], body = body[:4], body[4:10].strip(), body[10:]
    m["text"] = body.replace("\r\n", "\n").strip()
    pos = _position(m["text"]) if m["text"] else None
    if pos:
        m["lat"], m["lon"] = pos
    return m


def _position(text):
    """A few common free-text position formats (e.g. 'N38123W076456' or 'POSN38.123W076.456')."""
    import re
    mm = re.search(r"([NS])\s?(\d{2})(\d{3})\s?,?([EW])\s?(\d{3})(\d{3})", text)
    if mm:
        lat = int(mm.group(2)) + int(mm.group(3)) / 600.0
        lon = int(mm.group(5)) + int(mm.group(6)) / 600.0
        lat, lon = (lat if mm.group(1) == "N" else -lat), (lon if mm.group(4) == "E" else -lon)
        if abs(lat) <= 90 and abs(lon) <= 180:
            return round(lat, 4), round(lon, 4)
    mm = re.search(r"([NS])\s?(\d{1,2}\.\d+)\s?,?\s?([EW])\s?(\d{1,3}\.\d+)", text)
    if mm:
        lat, lon = float(mm.group(2)), float(mm.group(4))
        lat, lon = (lat if mm.group(1) == "N" else -lat), (lon if mm.group(3) == "E" else -lon)
        if abs(lat) <= 90 and abs(lon) <= 180:
            return round(lat, 4), round(lon, 4)
    return None


class MSKDemod:
    """acarsdec's MSK demodulator, one channel, fed with AM audio at 12.5 kHz."""

    def __init__(self):
        self.phi = 0.0
        self.clk = 0.0
        self.df = 0.0
        self.S = 0
        self.inb = np.zeros(FLEN, np.complex128)
        self.out = 0
        self.nbits = 8
        self.state = "WSYN"
        self.blk = bytearray()
        self.crcb = bytearray()
        self.lvl_sum, self.bit_count = 0.0, 0

    def process(self, audio: np.ndarray):
        """Returns a list of (raw block bytes, crc bytes, level dB)."""
        found = []
        p, clk = self.phi, self.clk
        i, n = 0, len(audio)
        inb = self.inb
        while i < n:
            s = 1800.0 / INTRATE * 2.0 * math.pi + self.df
            thr = 3 * math.pi / 2.0 - s / 2
            k = max(1, int(math.ceil((thr - clk) / s)))     # samples until the next bit decision
            k = min(k, n - i)
            ph = p + s * np.arange(1, k + 1)
            mixed = audio[i:i + k] * np.exp(-1j * ph)
            p = float(ph[-1] % (2 * math.pi))
            clk += s * k
            if k >= FLEN:
                inb = mixed[-FLEN:].astype(np.complex128)
            else:
                inb = np.concatenate([inb[k:], mixed])
            i += k
            if clk >= thr:
                clk -= 3 * math.pi / 2.0
                o = int(MFLTOVER * (clk / s + 0.5))
                o = min(o, MFLTOVER)
                v = np.dot(_H[o:o + MFLTOVER * FLEN:MFLTOVER], inb)
                lvl = abs(v)
                v = v / (lvl + 1e-8)
                self.lvl_sum += lvl * lvl / 4
                self.bit_count += 1
                if self.S & 1:
                    vo = v.imag
                    dphi = -v.real if vo >= 0 else v.real
                else:
                    vo = v.real
                    dphi = v.imag if vo >= 0 else -v.imag
                bit = -vo if self.S & 2 else vo
                self.S += 1
                self.df = PLLC * self.df + (1.0 - PLLC) * PLLG * dphi
                self.out = (self.out >> 1) | (0x80 if bit > 0 else 0)
                self.nbits -= 1
                if self.nbits <= 0:
                    r = self._byte(self.out)
                    if r:
                        found.append(r)
        self.inb, self.phi, self.clk = inb, p, clk
        return found

    def _reset(self):
        self.state, self.df, self.nbits = "WSYN", 0.0, 1

    def _byte(self, r):
        st = self.state
        if st == "WSYN":
            if r == SYN:
                self.state, self.nbits = "SYN2", 8
            elif r == (~SYN & 0xFF):
                self.S ^= 2
                self.state, self.nbits = "SYN2", 8
            else:
                self.nbits = 1
        elif st == "SYN2":
            if r == SYN:
                self.state, self.nbits = "SOH1", 8
            elif r == (~SYN & 0xFF):
                self.S ^= 2
                self.nbits = 8
            else:
                self._reset()
        elif st == "SOH1":
            if r == SOH:
                self.blk = bytearray()
                self.errs = 0
                self.lvl_sum, self.bit_count = 0.0, 0
                self.state, self.nbits = "TXT", 8
            else:
                self._reset()
        elif st == "TXT":
            self.blk.append(r)
            if not odd(r):
                self.errs += 1
                if self.errs > 4:
                    self._reset()
                    return None
            if r in (ETX, ETB):
                self.state, self.nbits = "CRC1", 8
            elif len(self.blk) > 240:
                self._reset()
            else:
                self.nbits = 8
        elif st == "CRC1":
            self.crcb = bytearray([r])
            self.state, self.nbits = "CRC2", 8
        elif st == "CRC2":
            self.crcb.append(r)
            lvl = 10 * math.log10(self.lvl_sum / max(1, self.bit_count) + 1e-20)
            self.state, self.nbits = "END", 8
            return bytes(self.blk), bytes(self.crcb), lvl
        elif st == "END":
            self._reset()
            self.nbits = 8
        return None


def check_block(blk: bytes, crcb: bytes):
    """Parity + CRC check, fixing up to 3 single-bit parity errors. Returns clean 7-bit text or None."""
    if len(blk) < 13:
        return None
    b = bytearray(blk)
    b[12] = (b[12] & (ETX | STX)) | (ETX & STX)          # STX or ETX
    bad = [i for i, x in enumerate(b) if not odd(x)]
    if len(bad) > 3:
        return None
    if crc16(bytes(b) + crcb) != 0:
        if not bad:
            return None
        import itertools
        fixed = False
        for flips in itertools.product(range(8), repeat=len(bad)):
            t = bytearray(b)
            for pos, bit in zip(bad, flips):
                t[pos] ^= 1 << bit
            if crc16(bytes(t) + crcb) == 0:
                b, fixed = t, True
                break
        if not fixed:
            return None
    if any(not odd(x) for x in b):
        return None
    return bytes(x & 0x7F for x in b)


class ACARSChannel:
    """Complex baseband of one ACARS channel -> AM audio at 12.5 kHz -> MSK -> messages."""

    def __init__(self, fs_in: float, freq: float):
        self.freq = freq
        self.rs = Rational.for_rates(fs_in, INTRATE, taps_per_phase=32)   # a sharp filter matters here
        self.lp = FIR(signal.firwin(31, 4500, fs=INTRATE).astype(np.float32))
        self.demod = MSKDemod()
        self.dc_state = np.zeros(1)
        self.noise = None

    def process(self, iq):
        x = self.rs.process(iq.astype(np.complex64))
        if not len(x):
            return []
        x = self.lp.process(x)
        a = np.abs(x).astype(np.float64)
        # carrier gate: ACARS is bursty, so skip the (Python) bit loop while there is only noise,
        # but keep feeding it for a moment after the carrier drops
        p = float(np.mean(a * a))
        self.noise = p if self.noise is None else min(p, self.noise * 1.002 + 1e-30)
        active = p > self.noise * 2.5
        if active:
            self.hang = 6
        elif getattr(self, "hang", 0) > 0:
            self.hang -= 1
            active = True
        if not active:
            self.demod._reset()
            return []
        # continuous DC removal (a per-block mean would put a step into the audio every block)
        a, self.dc_state = signal.lfilter([1, -1], [1, -0.97], a, zi=self.dc_state)
        out = []
        for blk, crcb, lvl in self.demod.process(a / math.sqrt(p + 1e-20)):
            txt = check_block(blk, crcb)
            if txt:
                m = parse_block(txt, freq=self.freq, level=round(lvl, 1))
                if m:
                    out.append(m)
        return out


# ------------------------------------------------------------------ test signal generator
def encode_audio(mode="2", reg=".N123AB", ack="\x15", label="H1", bid="1", text="", msgno="M01A",
                 flight="AA1234", fs=INTRATE) -> np.ndarray:
    """MSK audio of one ACARS block (used by the self-tests; checked against acarsdec)."""
    def par(c):
        c &= 0x7F
        return c | (0x80 if bin(c).count("1") % 2 == 0 else 0)
    body = mode + reg[-7:].rjust(7, ".") + ack + label + bid
    if text or "0" <= bid <= "9":
        body += "\x02" + ((msgno + flight.ljust(6)[:6]) if "0" <= bid <= "9" else "") + text
    data = bytearray(par(ord(c)) for c in body) + bytearray([ETX])
    crc = crc16(bytes(data))
    frame = bytearray([0xFF] * 16 + [par(ord("+")), par(ord("*")), SYN, SYN, SOH]) + data + \
        bytearray([crc & 0xFF, crc >> 8, DEL])
    bits = []
    for byte in frame:
        bits += [(byte >> i) & 1 for i in range(8)]
    # MSK built as offset-QPSK with half-cosine pulses on an 1800 Hz carrier; the symbol for bit k
    # is the bit flipped on every other pair, which is how acarsdec's demodulator reads it back
    T = 1 / 2400.0
    nb = len(bits)
    t = np.arange(int((nb + 2) * T * fs)) / fs
    i_ch, q_ch = np.zeros_like(t), np.zeros_like(t)
    for k, b in enumerate(bits):
        sym = 1.0 if (b ^ ((k // 2) & 1)) else -1.0
        lo, hi = int(max(0, (k - 1) * T * fs)), int(min(len(t), (k + 1) * T * fs + 1))
        tt = t[lo:hi]
        m = (tt >= (k - 1) * T) & (tt < (k + 1) * T)
        pulse = sym * np.cos(np.pi * (tt[m] - k * T) / (2 * T))
        (i_ch if k % 2 == 0 else q_ch)[lo:hi][m] += pulse
    out = i_ch * np.cos(2 * np.pi * 1800 * t) - q_ch * np.sin(2 * np.pi * 1800 * t)
    lead = np.zeros(int(0.05 * fs))
    return np.concatenate([lead, out, lead]).astype(np.float32)
