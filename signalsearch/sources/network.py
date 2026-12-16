"""Network sources: rtl_tcp servers and KiwiSDR receivers."""
from __future__ import annotations

import json
import logging
import socket
import struct
import threading
import time

import numpy as np

from .base import Source

log = logging.getLogger("net")

RTL_GAINS_R820T = [0.0, 0.9, 1.4, 2.7, 3.7, 7.7, 8.7, 12.5, 14.4, 15.7, 16.6, 19.7, 20.7, 22.9, 25.4,
                   28.0, 29.7, 32.8, 33.8, 36.4, 37.2, 38.6, 40.2, 42.1, 43.4, 43.9, 44.5, 48.0, 49.6]


class RtlTcpSource(Source):
    """Native rtl_tcp client (no extra Soapy module needed)."""
    kind = "rtltcp"
    label = "rtl_tcp"
    rates = [250e3, 1.024e6, 1.2e6, 1.44e6, 1.8e6, 2.048e6, 2.4e6]

    def __init__(self, host="127.0.0.1", port=1234, rate=2.048e6, center=146.52e6):
        super().__init__()
        self.host, self.port = host, int(port)
        self.rate, self.center = float(rate), float(center)
        self.sock = None
        self.gains = {"tuner": 30.0}
        self.label = f"rtl_tcp {host}:{port}"

    def _cmd(self, cmd: int, val: int):
        self.sock.sendall(struct.pack(">BI", cmd, int(val) & 0xFFFFFFFF))

    def open(self):
        self.sock = socket.create_connection((self.host, self.port), timeout=5)
        hdr = self._recv(12)
        if hdr[:4] != b"RTL0":
            raise IOError("not an rtl_tcp server")
        self.tuner = struct.unpack(">I", hdr[4:8])[0]
        self._cmd(0x02, self.rate)
        self._cmd(0x01, self.center)
        self._cmd(0x03, 0 if self.gain_mode_auto else 1)
        if not self.gain_mode_auto:
            self._cmd(0x04, self.gains["tuner"] * 10)
        self._cmd(0x05, self.ppm)

    def _recv(self, n):
        b = bytearray()
        while len(b) < n:
            c = self.sock.recv(n - len(b))
            if not c:
                raise IOError("rtl_tcp connection closed")
            b += c
        return bytes(b)

    def read(self, n):
        raw = np.frombuffer(self._recv(2 * n), np.uint8).astype(np.float32)
        raw = (raw - 127.4) / 128.0
        return (raw[0::2] + 1j * raw[1::2]).astype(np.complex64)

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def set_center(self, f):
        super().set_center(f)
        if self.sock:
            self._cmd(0x01, f)

    def set_agc(self, on):
        super().set_agc(on)
        if self.sock:
            self._cmd(0x03, 0 if on else 1)
            self._cmd(0x08, 1 if on else 0)

    def set_gain(self, name, value):
        super().set_gain(name, value)
        if self.sock:
            self._cmd(0x03, 1)
            self._cmd(0x04, round(float(value) * 10))

    def set_ppm(self, ppm):
        super().set_ppm(ppm)
        if self.sock:
            self._cmd(0x05, round(ppm))

    def set_setting(self, key, value):
        if key == "biastee" and self.sock:
            self._cmd(0x0E, 1 if str(value).lower() in ("1", "true", "on") else 0)
        if key == "direct_sampling" and self.sock:
            self._cmd(0x09, int(value))

    def describe(self):
        d = super().describe()
        d.update(gains=[dict(name="tuner", min=0, max=49.6, step=0.1, value=self.gains["tuner"])],
                 settings=[dict(key="biastee", name="Bias-T", type=0, value="false"),
                           dict(key="direct_sampling", name="Direct sampling (HF)", type=4,
                                options=["0", "1", "2"], value="0")],
                 freq_range=[24e6, 1766e6])
        return d


class KiwiSource(Source):
    """KiwiSDR in IQ mode (about 12 kHz wide). Experimental: the span is narrow, so the
    receiver re-tunes the Kiwi when you tune outside it."""
    kind = "kiwi"
    rates = [12000.0]

    def __init__(self, host: str, port: int = 8073, password: str = "", center: float = 7.074e6):
        super().__init__()
        self.host, self.port, self.password = host, int(port), password
        self.center = float(center)
        self.rate = 12000.0
        self.label = f"KiwiSDR {host}"
        self.ws = None
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.cv = threading.Condition(self.lock)
        self.thread = None
        self.running = False
        self.smeter = 0.0

    def open(self):
        import websocket  # websocket-client (apt: python3-websocket)
        url = f"ws://{self.host}:{self.port}/{int(time.time())}/SND"
        self.ws = websocket.create_connection(url, timeout=10)
        self._send(f"SET auth t=kiwi p={self.password}")
        self.running = True
        self.thread = threading.Thread(target=self._rx, daemon=True)
        self.thread.start()
        self._ka = threading.Thread(target=self._keepalive, daemon=True)
        self._ka.start()

    def _send(self, s):
        self.ws.send(s)

    def _setup(self):
        for m in ("SET AR OK in=12000 out=48000", "SET squelch=0 max=0", "SET genattn=0", "SET gen=0 mix=-1",
                  "SET ident_user=SignalSearch", "SET compression=0",
                  "SET agc=0 hang=0 thresh=-100 slope=6 decay=1000 manGain=60"):
            self._send(m)
        self._tune()

    def _tune(self):
        self._send(f"SET mod=iq low_cut=-6000 high_cut=6000 freq={self.center / 1e3:.3f}")

    def _keepalive(self):
        while self.running:
            time.sleep(5)
            try:
                self._send("SET keepalive")
            except Exception:
                break

    def _rx(self):
        while self.running:
            try:
                msg = self.ws.recv()
            except Exception as e:
                log.warning("kiwi rx: %s", e)
                break
            if isinstance(msg, str):
                continue
            tag, body = msg[:3], msg[3:]
            if tag == b"MSG":
                text = body.decode("utf-8", "replace").strip()
                for kv in text.split(" "):
                    if kv.startswith("sample_rate="):
                        try:
                            self.rate = float(kv.split("=", 1)[1])
                        except ValueError:
                            pass
                    if kv.startswith("audio_rate="):
                        self._setup()
                    if kv.startswith("too_busy") or kv.startswith("badp=1"):
                        log.warning("kiwi refused: %s", text)
                continue
            if tag != b"SND" or len(body) < 17:
                continue
            flags, seq = struct.unpack("<BI", body[0:5])
            self.smeter = struct.unpack(">H", body[5:7])[0] * 0.1 - 127
            data = body[7 + 10:]          # skip GPS timestamp block in IQ mode
            s = np.frombuffer(data, ">i2").astype(np.float32) / 32768.0
            iq = (s[0::2] + 1j * s[1::2]).astype(np.complex64)
            with self.cv:
                self.buf += iq.tobytes()
                if len(self.buf) > 8 * 12000 * 4:
                    del self.buf[: len(self.buf) - 8 * 12000 * 4]
                self.cv.notify()

    def read(self, n):
        need = n * 8
        with self.cv:
            while len(self.buf) < need and self.running:
                self.cv.wait(1.0)
            b = bytes(self.buf[:need])
            del self.buf[:need]
        return np.frombuffer(b, np.complex64).copy()

    def close(self):
        self.running = False
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass

    def set_center(self, f):
        super().set_center(f)
        if self.ws:
            self._tune()

    def describe(self):
        d = super().describe()
        d.update(freq_range=[10e3, 30e6], gains=[])
        return d
