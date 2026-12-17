"""AIS (ship tracking) decoded inside Signal Search.

AIS is 9600 bit/s GMSK on 161.975 MHz (channel A / 87B) and 162.025 MHz (channel B / 88B).
Chain per channel: 48 kHz complex baseband -> FM discriminator -> slow DC (tuning error) removal ->
5 samples per bit, all 5 sampling phases tried -> NRZI -> HDLC flags, bit de-stuffing, CRC-16 (X.25)
-> 168..1008 bit payload -> message fields.

Message types decoded: 1/2/3 and 18/19 (positions), 4 (base station), 5 and 24 (ship name, call sign,
type, size, destination), 9 (SAR aircraft), 21 (aids to navigation), 27 (long-range position).
"""
from __future__ import annotations

import time

import numpy as np
from scipy import signal

from ..dsp.filters import FIR, Rational

AIS_A, AIS_B = 161.975e6, 162.025e6
SIXBIT = "@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_ !\"#$%&'()*+,-./0123456789:;<=>?"
NAV_STATUS = ["Under way (engine)", "At anchor", "Not under command", "Restricted manoeuvrability",
              "Constrained by draught", "Moored", "Aground", "Fishing", "Under way (sailing)", "", "", "",
              "", "", "AIS-SART", ""]


def ship_type_text(t):
    if t is None:
        return ""
    first = {2: "WIG", 4: "High-speed craft", 6: "Passenger", 7: "Cargo", 8: "Tanker", 9: "Other"}
    special = {30: "Fishing", 31: "Towing", 32: "Towing (large)", 33: "Dredging", 34: "Diving", 35: "Military",
               36: "Sailing", 37: "Pleasure craft", 50: "Pilot", 51: "Search and rescue", 52: "Tug",
               53: "Port tender", 54: "Anti-pollution", 55: "Law enforcement", 58: "Medical transport"}
    if t in special:
        return special[t]
    return first.get(t // 10, "")


# ------------------------------------------------------------------ bit helpers
def _crc_table():
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0x8408 if c & 1 else c >> 1
        t.append(c)
    return t


_CRC = _crc_table()


def crc_x25(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc = (crc >> 8) ^ _CRC[(crc ^ b) & 0xFF]
    return crc


class Bits:
    def __init__(self, bits):
        self.b = bits

    def u(self, start, n):
        v = 0
        for x in self.b[start:start + n]:
            v = (v << 1) | int(x)
        if start + n > len(self.b):
            v <<= start + n - len(self.b)
        return v

    def s(self, start, n):
        v = self.u(start, n)
        return v - (1 << n) if v & (1 << (n - 1)) else v

    def text(self, start, n):
        out = "".join(SIXBIT[self.u(start + i, 6)] for i in range(0, n - n % 6, 6) if start + i + 6 <= len(self.b))
        return out.rstrip("@ ").replace("@", " ").strip()


def _pos(b: Bits, lon_at, lat_at, lon_bits=28, lat_bits=27, scale=600000.0):
    lon, lat = b.s(lon_at, lon_bits) / scale, b.s(lat_at, lat_bits) / scale
    if abs(lon) > 180 or abs(lat) > 90:
        return None, None
    return round(lat, 6), round(lon, 6)


def parse(bits) -> dict | None:
    """Decode an AIS payload given as a sequence of 0/1 (MSB first)."""
    b = Bits(list(bits))
    if len(b.b) < 38:
        return None
    t = b.u(0, 6)
    m = dict(type=t, mmsi=b.u(8, 30))
    try:
        if t in (1, 2, 3):
            lat, lon = _pos(b, 61, 89)
            sog, cog, hdg = b.u(50, 10), b.u(116, 12), b.u(128, 9)
            rot = b.s(42, 8)
            m.update(lat=lat, lon=lon, status=NAV_STATUS[b.u(38, 4)],
                     sog=None if sog == 1023 else sog / 10, cog=None if cog == 3600 else cog / 10,
                     heading=None if hdg == 511 else hdg, rot=None if rot == -128 else rot)
        elif t == 4:
            lat, lon = _pos(b, 79, 107)
            m.update(lat=lat, lon=lon, base=True,
                     utc=f"{b.u(38, 14):04d}-{b.u(52, 4):02d}-{b.u(56, 5):02d} {b.u(61, 5):02d}:{b.u(66, 6):02d}:{b.u(72, 6):02d}")
        elif t == 5:
            m.update(callsign=b.text(70, 42), name=b.text(112, 120), ship_type=b.u(232, 8),
                     length=b.u(240, 9) + b.u(249, 9), beam=b.u(258, 6) + b.u(264, 6),
                     eta=f"{b.u(274, 4):02d}-{b.u(278, 5):02d} {b.u(283, 5):02d}:{b.u(288, 6):02d}",
                     draught=b.u(294, 8) / 10, destination=b.text(302, 120), imo=b.u(40, 30) or None)
        elif t in (18, 19):
            lat, lon = _pos(b, 57, 85)
            sog, cog, hdg = b.u(46, 10), b.u(112, 12), b.u(124, 9)
            m.update(lat=lat, lon=lon, sog=None if sog == 1023 else sog / 10,
                     cog=None if cog == 3600 else cog / 10, heading=None if hdg == 511 else hdg, class_b=True)
            if t == 19:
                m.update(name=b.text(143, 120), ship_type=b.u(263, 8),
                         length=b.u(271, 9) + b.u(280, 9), beam=b.u(289, 6) + b.u(295, 6))
        elif t == 9:
            lat, lon = _pos(b, 61, 89)
            alt, sog = b.u(38, 12), b.u(50, 10)
            m.update(lat=lat, lon=lon, sar=True, alt_m=None if alt == 4095 else alt,
                     sog=None if sog == 1023 else sog, cog=b.u(116, 12) / 10)
        elif t == 21:
            lat, lon = _pos(b, 164, 192)
            m.update(lat=lat, lon=lon, aton=True, aid_type=b.u(38, 5), name=b.text(43, 120))
        elif t == 24:
            part = b.u(38, 2)
            if part == 0:
                m.update(name=b.text(40, 120), part="A")
            else:
                m.update(ship_type=b.u(40, 8), callsign=b.text(90, 42),
                         length=b.u(132, 9) + b.u(141, 9), beam=b.u(150, 6) + b.u(156, 6), part="B")
        elif t == 27:
            lat, lon = _pos(b, 62, 44, 18, 17, 600.0)
            m.update(lat=lat, lon=lon, sog=b.u(79, 6), cog=b.u(85, 9), status=NAV_STATUS[b.u(40, 4)])
    except Exception:
        pass
    return m


def to_nmea(bits, channel="A") -> str:
    """The payload as an !AIVDM sentence (handy for other software and for checking)."""
    bits = list(bits)
    pad = (-len(bits)) % 6
    bits += [0] * pad
    chars = []
    for i in range(0, len(bits), 6):
        v = int("".join(map(str, bits[i:i + 6])), 2)
        chars.append(chr(v + 48 if v < 40 else v + 56))
    body = f"AIVDM,1,1,,{channel},{''.join(chars)},{pad}"
    cs = 0
    for c in body:
        cs ^= ord(c)
    return f"!{body}*{cs:02X}"


# ------------------------------------------------------------------ demodulator
class AISChannel:
    fs = 48000.0
    sps = 5

    def __init__(self, fs_in: float, name="A"):
        self.name = name
        self.rs = Rational.for_rates(fs_in, self.fs)
        self.chan = FIR(signal.firwin(63, 11000, fs=self.fs).astype(np.float32))   # IQ channel filter
        self.lp = FIR(signal.firwin(41, 6000, fs=self.fs).astype(np.float32))
        self.last = np.complex64(0)
        self.hist = np.zeros(0, np.float32)       # recent discriminator samples
        self.pw = np.zeros(0, np.float32)         # and their power
        self.seen = {}                             # payload -> time (de-duplication)

    def process(self, iq) -> list[dict]:
        x = self.rs.process(iq.astype(np.complex64))
        if not len(x):
            return []
        x = self.chan.process(x)
        prev = np.concatenate([[self.last], x[:-1]])
        self.last = x[-1]
        f = np.angle(x * np.conj(prev)).astype(np.float32) * (self.fs / (2 * np.pi))
        f = self.lp.process(f)
        keep = int(self.fs * 0.16)                 # longer than the longest (5-slot) AIS burst
        self.hist = np.concatenate([self.hist, f])
        self.pw = np.concatenate([self.pw, (x.real ** 2 + x.imag ** 2).astype(np.float32)])
        if len(self.hist) < keep + int(self.fs * 0.25):
            return []
        work, pw = self.hist, self.pw
        self.hist, self.pw = work[-keep:], pw[-keep:]
        out = []
        # tuning error: power-weighted average over ~100 bits (NRZI data is close to balanced, and
        # weighting by power keeps the noise either side of a burst from pulling it)
        k = np.ones(480, np.float32)
        dc = (np.convolve(work * pw, k, "same") / (np.convolve(pw, k, "same") + 1e-20)).astype(np.float32)
        v = work - dc
        now = time.time()
        for p in range(self.sps):
            sym = v[p::self.sps] > 0
            if len(sym) < 64:
                continue
            bits = (sym[1:] == sym[:-1]).astype(np.uint8)        # NRZI: no change = 1
            for payload in _frames(bits):
                key = payload.tobytes()
                if now - self.seen.get(key, 0) < 3:
                    continue
                self.seen[key] = now
                msg = parse(payload)
                if msg:
                    msg["channel"] = self.name
                    msg["nmea"] = to_nmea(payload, self.name)
                    out.append(msg)
        if len(self.seen) > 400:
            self.seen = {k: t for k, t in self.seen.items() if now - t < 10}
        return out


_W = 1 << np.arange(7, -1, -1)


def _frames(bits: np.ndarray):
    """HDLC frames between 0x7E flags whose CRC is good -> payload bits (MSB first per AIS field)."""
    n = len(bits)
    if n < 200:
        return
    win = np.lib.stride_tricks.as_strided(bits, shape=(n - 7, 8), strides=(bits.strides[0], bits.strides[0]))
    flags = np.flatnonzero(win @ _W == 0x7E)
    if len(flags) < 2:
        return
    for a, b in zip(flags[:-1], flags[1:]):
        raw = bits[a + 8:b]
        if not 168 <= len(raw) <= 1100:
            continue
        d = _destuff(raw)
        if d is None or len(d) % 8 or len(d) < 72:
            continue
        nbytes = len(d) // 8
        by = np.packbits(d.reshape(nbytes, 8)[:, ::-1], axis=1).ravel()   # sent LSB first
        if crc_x25(by.tobytes()) != 0xF0B8:
            continue
        data = d[:-16].reshape(-1, 8)[:, ::-1].ravel()                       # payload, MSB first
        yield data.astype(np.uint8)


def _destuff(raw):
    """Remove the 0 sent after every five 1s; six 1s in a row means this is not a frame."""
    idx = np.arange(len(raw))
    last_zero = np.maximum.accumulate(np.where(raw == 0, idx, -1))
    run = idx - last_zero                              # length of the run of 1s ending here
    if run.max(initial=0) >= 6:
        return None
    prev = np.concatenate([[0], run[:-1]])
    return raw[~((raw == 0) & (prev == 5))]


# ------------------------------------------------------------------ test signal generator
def encode(payload_bits, fs=48000.0) -> np.ndarray:
    """A complete AIS burst (ramp, training, flags, stuffed data + CRC, GMSK) as complex baseband."""
    data = np.array(payload_bits, np.uint8)
    pad = (-len(data)) % 8
    data = np.concatenate([data, np.zeros(pad, np.uint8)])
    sent = data.reshape(-1, 8)[:, ::-1].ravel()                           # each byte LSB first
    by = np.packbits(sent.reshape(-1, 8)[:, ::-1], axis=1).ravel()
    fcs = crc_x25(by.tobytes()) ^ 0xFFFF
    fcs_bits = [(fcs >> i) & 1 for i in range(16)]                       # low byte first, LSB first
    body = list(sent) + fcs_bits
    stuffed, ones = [], 0
    for x in body:
        stuffed.append(int(x))
        ones = ones + 1 if x else 0
        if ones == 5:
            stuffed.append(0)
            ones = 0
    flag = [0, 1, 1, 1, 1, 1, 1, 0]
    bits = [0, 1] * 12 + flag + stuffed + flag + [0] * 8
    level, syms = 1, []
    for x in bits:                     # NRZI: a 0 toggles
        if not x:
            level = -level
        syms.append(level)
    sps = int(fs / 9600)
    nrz = np.repeat(np.array(syms, np.float32), sps)
    t = np.arange(-2 * sps, 2 * sps + 1) / sps
    bt = 0.4
    g = np.exp(-2 * (np.pi * bt) ** 2 * t ** 2 / np.log(2))
    g /= g.sum()
    freq = np.convolve(np.concatenate([np.ones(sps * 8) * nrz[0], nrz, np.ones(sps * 8) * nrz[-1]]), g, "same")
    phase = 2 * np.pi * np.cumsum(freq * 2400.0) / fs
    return np.exp(1j * phase).astype(np.complex64)


def nmea_payload_bits(sentence: str):
    """Payload bits of an !AIVDM sentence (single-part)."""
    f = sentence.split(",")
    payload, pad = f[5], int(f[6].split("*")[0])
    bits = []
    for c in payload:
        v = ord(c) - 48
        if v > 40:
            v -= 8
        bits += [(v >> k) & 1 for k in range(5, -1, -1)]
    return bits[:len(bits) - pad] if pad else bits
