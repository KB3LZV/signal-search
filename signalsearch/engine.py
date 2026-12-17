"""Receiver engine: owns the SDR source, the reader/DSP threads, the shared
channelizer, the spectrum, every VFO, decoders and recorders."""
from __future__ import annotations

import logging
import os
import queue
import threading
import time
import wave

import numpy as np

from . import decoders
from .datamodes.aprs import DirewolfDecoder, Stations
from .datamodes.textmodes import TextDecoder
from .datamodes.wsjt import MODES as WSJT_MODES, SlotDecoder
from .dsp.channelizer import Channelizer
from .dsp.spectrum import SignalFinder, SpectrumAccumulator
from .dsp.vfo import MODES, VFO

log = logging.getLogger("engine")


def make_source(spec: dict):
    kind = spec.get("kind", "demo")
    center = float(spec.get("center") or 146.7e6)
    rate = float(spec.get("rate") or 0) or None
    if kind == "demo":
        from .sources.demo import DemoSource
        return DemoSource(rate=rate or 2.048e6, center=center)
    if kind == "file":
        from .sources.demo import IQFileSource
        return IQFileSource(spec["path"], rate=rate, center=center)
    if kind == "rtltcp":
        from .sources.network import RtlTcpSource
        host, _, port = (spec.get("args") or "127.0.0.1:1234").partition(":")
        return RtlTcpSource(host, int(port or 1234), rate=rate or 2.048e6, center=center)
    if kind == "kiwi":
        from .sources.network import KiwiSource
        host, _, port = (spec.get("args") or "").partition(":")
        return KiwiSource(host, int(port or 8073), spec.get("password", ""), center=center)
    if kind == "soapy":
        from .sources.soapy import SoapySource
        return SoapySource(spec.get("args", ""), rate=rate, center=center, antenna=spec.get("antenna"))
    raise ValueError(f"unknown source kind {kind}")


def friendly_error(spec, e):
    kind, args = spec.get("kind"), spec.get("args") or ""
    msg = str(e)
    if isinstance(e, ConnectionRefusedError):
        return f"Nothing is listening at {args or 'that address'}. Is the server running there?"
    if isinstance(e, (TimeoutError, OSError)) and kind in ("rtltcp", "kiwi"):
        return f"Could not reach {args}: {msg}"
    if kind == "soapy" and ("no match" in msg.lower() or "not found" in msg.lower()):
        return "That radio was not found. Check it is plugged in, then press Rescan in Settings."
    if "usb_claim_interface" in msg or "LIBUSB_ERROR_ACCESS" in msg or "permission" in msg.lower():
        return "No permission to use the USB radio. Log out and back in (or reboot) after installing."
    if "busy" in msg.lower() or "LIBUSB_ERROR_BUSY" in msg:
        return "The radio is in use by another program (or the TV driver). Close it or reboot."
    return f"{type(e).__name__}: {msg}"


class Recorder:
    def __init__(self, path, rate, channels=1):
        self.path = path
        self.w = wave.open(path, "wb")
        self.w.setnchannels(channels)
        self.w.setsampwidth(2)
        self.w.setframerate(int(round(rate)))
        self.bytes = 0
        self.started = time.time()

    def write(self, b: bytes):
        self.w.writeframes(b)
        self.bytes += len(b)

    def close(self):
        try:
            self.w.close()
        except Exception:
            pass


class Engine:
    def __init__(self, cfg, emit):
        """emit(kind, payload) is called from DSP threads; the server marshals it to asyncio."""
        self.cfg = cfg
        self.emit = emit
        self.lock = threading.RLock()
        self.source = None
        self.source_error = None
        self.vfos: dict[int, VFO] = {}
        self.chan = None
        self.spec = None
        self.finder = SignalFinder()
        self.signals = []
        self.gen = 0
        self.q = queue.Queue(maxsize=24)
        self.running = False
        self.threads = []
        self.drops = 0
        self.load = 0.0
        self.iq_rec = None
        self.nb = dict(enabled=False, threshold=8.0)
        self.dc_remove = True
        self._dc = np.complex64(0)
        self._last_sig_scan = 0.0
        self._evt_t = {}
        self.aprs = Stations()
        self.wsjt_log = []          # recent FT8/JT65/... decodes, newest last
        self.text_log = {}          # vfo id -> recent decoded PSK31/RTTY text
        self.raw_sinks = []         # decoders fed the radio's raw IQ (ADS-B, VDL2, HFDL)
        self.aircraft = []          # latest ADS-B table
        self.air_pos = {}           # positions reported over ACARS/VDL2/HFDL, by address or flight
        self.air_msgs = []          # ACARS / VDL2 / HFDL messages, newest last
        self.ships = {}             # AIS, by MMSI
        self.sat_msgs = []          # Inmarsat / Iridium messages
        self.iridium = {}           # Iridium satellites (by id) and beams heard in ring alerts
        from .monitors import MonitorManager
        self.monitors = MonitorManager(self)

    # ---------------------------------------------------------------- source
    def start(self, spec: dict | None = None):
        spec = dict(spec or self.cfg["source"])
        self.stop()
        try:
            src = make_source(spec)
            src.open()
        except Exception as e:
            log.warning("source failed: %s: %s", type(e).__name__, e)
            self.source_error = friendly_error(spec, e)
            if spec.get("kind") != "demo":
                # fall back to the demo band so the UI stays usable
                src = make_source({"kind": "demo", "center": 146.7e6})
                src.open()
            else:
                raise
        else:
            self.source_error = None
        self.source = src
        self.spec = spec
        with self.lock:
            self.chan = Channelizer(src.rate)
            self.spec_acc = SpectrumAccumulator(self.chan.N, src.rate, self.cfg.get("fps", 20))
            for v in self.vfos.values():
                v.dirty = True
        self.running = True
        self.threads = [threading.Thread(target=self._reader, name="reader", daemon=True),
                        threading.Thread(target=self._dsp, name="dsp", daemon=True)]
        for t in self.threads:
            t.start()
        self.emit("source", self.describe())

    def stop(self):
        self.running = False
        for t in self.threads:
            t.join(timeout=2)
        self.threads = []
        if self.source:
            try:
                self.source.close()
            except Exception:
                pass
        self.source = None

    def describe(self):
        s = self.source
        d = s.describe() if s else {}
        d.update(error=self.source_error, fft=self.chan.N if self.chan else 0,
                 nb=self.nb, dc_remove=self.dc_remove, iq_recording=bool(self.iq_rec))
        return d

    def set_center(self, f: float):
        s = self.source
        if not s:
            return
        lo, hi = s.describe().get("freq_range", [0, 6e9])
        f = float(min(max(f, lo), hi))
        if s.kind == "file":
            return
        s.set_center(f)
        with self.lock:
            self.gen += 1
            self.chan = Channelizer(s.rate)
            for v in self.vfos.values():
                v.dirty = True
        self.emit("center", dict(center=f, rate=s.rate))

    def ensure_in_span(self, freq: float, margin: float = 0.06):
        """Retune the SDR if a frequency falls outside the captured span."""
        s = self.source
        if not s or self.monitors.active:
            return                  # a monitor owns the radio's tuning until it is stopped
        half = s.rate / 2 * (1 - margin)
        if abs(freq - s.center) > half:
            # keep the VFO off the DC spike: put it at +1/4 span
            self.set_center(freq - s.rate * 0.25 if s.kind != "kiwi" else freq)

    def device(self, patch: dict):
        s = self.source
        if not s:
            return
        if "agc" in patch:
            s.set_agc(bool(patch["agc"]))
        for g, v in (patch.get("gains") or {}).items():
            s.set_gain(g, v)
        for k, v in (patch.get("settings") or {}).items():
            s.set_setting(k, v)
        if "ppm" in patch:
            s.set_ppm(float(patch["ppm"]))
        if "nb" in patch:
            self.nb.update(patch["nb"])
        if "dc_remove" in patch:
            self.dc_remove = bool(patch["dc_remove"])
        if "rate" in patch and float(patch["rate"]) != s.rate:
            spec = dict(self.spec, rate=float(patch["rate"]), center=s.center)
            self.start(spec)
            return
        self.emit("source", self.describe())

    # ---------------------------------------------------------------- threads
    def _reader(self):
        src = self.source
        n = int(2 ** np.ceil(np.log2(max(src.rate / 30, 1024))))
        while self.running:
            try:
                x = src.read(n)
            except Exception as e:
                log.warning("read error: %s", e)
                self.source_error = str(e)
                self.emit("source", self.describe())
                time.sleep(1)
                continue
            try:
                self.q.put_nowait((self.gen, x))
            except queue.Full:
                self.drops += 1
                try:
                    self.q.get_nowait()
                except queue.Empty:
                    pass

    def _dsp(self):
        t_proc, t_audio = 0.0, 0.0
        last_report = time.time()
        while self.running:
            try:
                gen, x = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if gen != self.gen:
                continue
            t0 = time.perf_counter()
            try:
                self._process(x)
            except Exception:
                log.exception("dsp")
            t_proc += time.perf_counter() - t0
            t_audio += len(x) / self.source.rate
            if time.time() - last_report > 1.0:
                self.load = t_proc / max(t_audio, 1e-6)
                t_proc = t_audio = 0.0
                last_report = time.time()

    def _process(self, x):
        if self.dc_remove:
            m = x.mean()
            self._dc = 0.95 * self._dc + 0.05 * m
            x = x - self._dc
        if self.nb["enabled"]:
            mag = np.abs(x)
            ref = np.median(mag[:: max(1, len(mag) // 2048)]) + 1e-12
            hit = mag > ref * float(self.nb["threshold"])
            if hit.any():
                hit = hit | np.roll(hit, 1) | np.roll(hit, -1) | np.roll(hit, 2)
                x = np.where(hit, 0, x).astype(np.complex64)
        if self.iq_rec:
            s = np.empty(2 * len(x), np.int16)
            s[0::2] = np.clip(x.real * 32767, -32767, 32767)
            s[1::2] = np.clip(x.imag * 32767, -32767, 32767)
            self.iq_rec.write(s.tobytes())
            if self.iq_rec.bytes > 4e9:
                self.stop_iq_recording()
        for sink in list(self.raw_sinks):
            try:
                sink.feed(x)
            except Exception:
                log.exception("raw sink")
        with self.lock:
            chan = self.chan
            X, b0 = chan.process(x)
            if X is None:
                return
            center = self.source.center
            db = self.spec_acc.add(X, chan.L)
            if db is not None:
                self.emit("spectrum", (db, center, self.source.rate))
                now = time.time()
                if now - self._last_sig_scan > 1.0 and self.spec_acc.avg is not None:
                    self._last_sig_scan = now
                    self.signals = self.finder.scan(self.spec_acc.avg, self.source.rate, center, now)
            vfos = list(self.vfos.values())
        for v in vfos:
            a = v.process(X, b0, chan, center)
            if a is None or len(a) == 0:
                continue
            pcm = np.clip(a * 32767, -32767, 32767).astype("<i2").tobytes()
            if v.recording:
                v.recording.write(pcm)
            self.emit("audio", (v.id, v.audio_rate, pcm))

    # ---------------------------------------------------------------- VFOs
    def create_vfo(self, freq, mode="NFM", owner=None, **kw):
        with self.lock:
            if len(self.vfos) >= int(self.cfg.get("max_vfos", 8)):
                raise RuntimeError("receiver limit reached (max_vfos)")
            v = VFO(self, freq, mode, owner)
            self.vfos[v.id] = v
        self.ensure_in_span(freq)
        if kw:
            self.update_vfo(v.id, **kw)
        self._sync_decoder(v)
        return v

    def update_vfo(self, vid, **kw):
        v = self.vfos.get(int(vid))
        if not v:
            return None
        old = (v.mode, v.freedv_mode, v.rtty_baud, v.rtty_shift, v.rtty_reverse)
        if "freq" in kw:
            self.ensure_in_span(float(kw["freq"]))
        v.update(**kw)
        if (v.mode, v.freedv_mode, v.rtty_baud, v.rtty_shift, v.rtty_reverse) != old:
            self._sync_decoder(v)
        return v

    def delete_vfo(self, vid):
        with self.lock:
            v = self.vfos.pop(int(vid), None)
        if v:
            if v.decoder:
                v.decoder.stop()
            if v.recording:
                v.recording.close()

    def on_vfo_rebuilt(self, v):
        pass

    def _sync_decoder(self, v):
        if v.decoder:
            v.decoder.stop()
            v.decoder = None
        dig = MODES[v.mode].get("digital")
        if not dig:
            return
        tools = decoders.status(self.cfg.data)
        try:
            if dig == "dsd":
                if not tools["dsd"]:
                    raise RuntimeError("dsd-fme is not installed (run scripts/install-decoders.sh)")
                rec = os.path.join(self.cfg.recordings_dir, "calls") if self.cfg["decoders"].get("per_call_recordings") else None
                v.decoder = decoders.DSDDecoder(v, v.mode, self._decoder_event, tools["dsd"], rec)
            elif dig == "freedv":
                if not tools["freedv"]:
                    raise RuntimeError("freedv_rx is not installed (run scripts/install-decoders.sh)")
                v.decoder = decoders.FreeDVDecoder(v, v.freedv_mode, self._decoder_event, tools["freedv"])
            elif dig == "aprs":
                if not tools["direwolf"]:
                    raise RuntimeError("Dire Wolf is not installed (sudo apt install direwolf)")
                v.decoder = DirewolfDecoder(v, tools["direwolf"], self._aprs_packet, self._decoder_event)
            elif dig == "wsjt":
                tool = WSJT_MODES[v.mode][1]
                if not tools[tool]:
                    pkg = "js8call" if tool == "js8" else "wsjtx"
                    raise RuntimeError(f"{tool} is not installed (sudo apt install {pkg})")
                v.decoder = SlotDecoder(v, v.mode, tools[tool], self._wsjt_decodes, self._decoder_event)
            elif dig == "text":
                v.decoder = TextDecoder(v, v.mode, self._text)
            elif dig == "satdump":
                from .datamodes import satcom
                exe = satcom.tools()["satdump"]
                if not exe:
                    raise RuntimeError("SatDump is not installed on the receiver (re-run install.sh to build it)")
                v.decoder = satcom.SatDumpDecoder(v, v.mode, exe, self.on_satmsg)
        except Exception as e:
            self.emit("event", dict(vfo=v.id, level="error", text=str(e)))

    def _decoder_event(self, v, ev):
        now = time.time()
        if now - self._evt_t.get(v.id, 0) < 0.2:
            v.dec_info = ev["info"]
            return
        self._evt_t[v.id] = now
        v.dec_info = ev["info"]
        self.emit("decoder", dict(vfo=v.id, **ev))

    # ---------------------------------------------------------------- data modes
    def _aprs_packet(self, v, pkt, source="rf"):
        st = self.aprs.add(pkt, source=source, freq=v.freq if v else None)
        if v is not None:
            v.dec_info = dict(v.decoder.info) if v.decoder else {}
        self.emit("aprs", dict(vfo=v.id if v else None, pkt=dict(self.aprs.packets[-1]), station=st))

    def _wsjt_decodes(self, v, decodes, info):
        v.dec_info = dict(info)
        self.wsjt_log = (self.wsjt_log + decodes)[-600:]
        self.emit("wsjt", dict(vfo=v.id, decodes=decodes, info=info))

    def _text(self, v, text, info):
        v.dec_info = dict(info)
        log = (self.text_log.get(v.id, "") + text)[-4000:]
        self.text_log[v.id] = log
        self.emit("text", dict(vfo=v.id, text=text, info=info))

    # ---------------------------------------------------------------- aircraft and ships
    def on_aircraft(self, table):
        self.aircraft = table
        self.emit("aircraft", dict(aircraft=table, info=self.monitors.state().get("info", {})))

    def on_airmsg(self, m):
        m.setdefault("t", time.time())
        self.air_msgs = (self.air_msgs + [m])[-600:]
        if m.get("lat") is not None:
            key = m.get("hex") or m.get("flight") or m.get("reg")
            if key:
                p = self.air_pos.get(key, dict(trail=[]))
                p.update({k: m.get(k) for k in ("hex", "flight", "reg", "lat", "lon", "alt", "src", "t")})
                p["trail"] = (p["trail"] + [[m["lat"], m["lon"], m.get("alt") or 0, round(m["t"])]])[-60:]
                self.air_pos[key] = p
                if len(self.air_pos) > 2000:
                    for k in sorted(self.air_pos, key=lambda k: self.air_pos[k]["t"])[:500]:
                        del self.air_pos[k]
        self.emit("airmsg", m)

    def on_satmsg(self, m):
        m.setdefault("t", time.time())
        self.sat_msgs = (self.sat_msgs + [m])[-500:]
        self.emit("satmsg", m)

    def on_iridium(self, p):
        now = time.time()
        if p.get("beam_pos"):
            key = f"b{p['sat']}-{p['beam']}"
        else:
            key = f"s{p['sat']}"
        x = self.iridium.get(key) or dict(track=[])
        x.update(p, t=now)
        if not p.get("beam_pos"):
            x["track"] = (x["track"] + [[p["lat"], p["lon"], round(now)]])[-120:]
        self.iridium[key] = x
        for k in [k for k, v in self.iridium.items() if now - v["t"] > 900]:
            del self.iridium[k]
        self.emit("iridium", dict(key=key, item=x))

    def on_datamsg(self, v, kind, m):
        if kind == "acars":
            m["src"] = "acars"
            self.on_airmsg(m)
        elif kind == "ais":
            self.on_ais(m)

    def on_ais(self, m):
        now = time.time()
        mmsi = m.get("mmsi")
        if not mmsi:
            return
        s = self.ships.get(mmsi) or dict(mmsi=mmsi, first=now, count=0, track=[])
        s["count"] += 1
        s["last"] = now
        for k, val in m.items():
            if k in ("type", "nmea", "mmsi") or val in (None, ""):
                continue
            s[k] = val
        s["last_type"] = m.get("type")
        if m.get("lat") is not None:
            tr = s["track"]
            if not tr or abs(tr[-1][0] - m["lat"]) + abs(tr[-1][1] - m["lon"]) > 2e-5:
                tr.append([m["lat"], m["lon"], round(now)])
                s["track"] = tr[-80:]
        self.ships[mmsi] = s
        if len(self.ships) > 3000:
            for k in sorted(self.ships, key=lambda k: self.ships[k]["last"])[:500]:
                del self.ships[k]
        self.emit("ship", dict(ship=s, nmea=m.get("nmea")))

    # ---------------------------------------------------------------- recording
    def _stamp(self):
        return time.strftime("%Y%m%d-%H%M%S")

    def start_recording(self, vid):
        v = self.vfos.get(int(vid))
        if not v or v.recording:
            return
        path = os.path.join(self.cfg.recordings_dir, f"{self._stamp()}_{int(v.freq)}Hz_{v.mode}.wav")
        v.recording = Recorder(path, v.audio_rate)

    def stop_recording(self, vid):
        v = self.vfos.get(int(vid))
        if v and v.recording:
            v.recording.close()
            v.recording = None

    def start_iq_recording(self):
        if self.iq_rec or not self.source:
            return
        path = os.path.join(self.cfg.recordings_dir, f"{self._stamp()}_{int(self.source.center)}Hz_IQ.wav")
        self.iq_rec = Recorder(path, self.source.rate, channels=2)

    def stop_iq_recording(self):
        r, self.iq_rec = self.iq_rec, None
        if r:
            r.close()

    # ---------------------------------------------------------------- status
    def meters(self):
        out = []
        for v in list(self.vfos.values()):
            out.append(dict(id=v.id, level=round(v.level_db, 1), noise=round(v.noise_db, 1),
                            sq=v.sq_open, oob=v.out_of_band, ctcss=v.ctcss,
                            dec=v.dec_info if v.decoder else None,
                            dec_running=bool(v.decoder and v.decoder.running),
                            rec=bool(v.recording)))
        return out
