"""SATCOM on L-band: Inmarsat STD-C and Aero (through SatDump) and Iridium (through gr-iridium and
iridium-toolkit). All need an L-band patch antenna and a low-noise amplifier (1.5-1.6 GHz).

Inmarsat: Signal Search extracts the channel you clicked (48 kHz complex) and streams it over UDP to
`satdump live <pipeline> --source net_source`. SatDump demodulates, decodes and parses it and sends
each message back as JSON over UDP. The pipelines are written to a private folder so the UDP
output can be switched on without touching SatDump's own files.

Iridium: the radio's raw IQ goes to iridium-extractor on stdin, its bursts to iridium-parser.py,
and the parsed frames to us (ring alerts with satellite and beam positions, pager messages) and to
`reassembler.py -m acars -a json` (aircraft ACARS over Iridium).
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np

from ..dsp.filters import Rational

log = logging.getLogger("satcom")

IQ_RATE = 48000.0
INMARSAT = {
    # mode: (SatDump pipeline id, symbol rate, half bandwidth Hz)
    "STDC":    ("inmarsat_std_c", 1200, 2500),
    "AERO6":   ("inmarsat_aero_6", 600, 1200),
    "AERO12":  ("inmarsat_aero_12", 1200, 1800),
    "AERO105": ("inmarsat_aero_105", 10500, 9000),
}
# Where to park the radio. The channels themselves differ by satellite: tune by clicking the signal.
STDC_CENTER = 1537.5e6          # Inmarsat-C (STD-C) NCS channels sit around 1537-1539 MHz
AERO_CENTER = 1545.5e6          # Inmarsat Aero channels sit around 1545-1546 MHz
IRIDIUM_CENTER = 1626.0e6      # the simplex (ring alert / paging) channels sit at 1626.0-1626.5 MHz


def find(name, extra=()):
    for c in (shutil.which(name), *extra):
        if c and os.path.exists(c):
            return c
    return None


def tools() -> dict:
    tk = None
    for d in ("/opt/signal-search/iridium-toolkit", os.path.expanduser("~/.local/share/signal-search/iridium-toolkit")):
        if os.path.exists(os.path.join(d, "iridium-parser.py")):
            tk = d
    return dict(satdump=find("satdump", ("/usr/bin/satdump", "/usr/local/bin/satdump")),
                iridium_extractor=find("iridium-extractor", ("/usr/local/bin/iridium-extractor",)),
                iridium_toolkit=tk)


def _pipelines_json(src_dir: str | None, udp_port: int) -> dict:
    """SatDump's Inmarsat pipelines with UDP JSON output switched on (comments stripped)."""
    base = None
    for d in filter(None, [src_dir, "/usr/share/satdump/pipelines", "/usr/local/share/satdump/pipelines"]):
        p = os.path.join(d, "Inmarsat.json")
        if os.path.exists(p):
            base = p
            break
    if not base:
        raise RuntimeError("SatDump's Inmarsat pipeline file was not found (is SatDump installed with Inmarsat support?)")
    text = open(base, encoding="utf-8").read()
    text = re.sub(r"(?m)^\s*//.*$", "", text)            # whole-line comments
    text = re.sub(r"(?<=[,\[{\s])//[^\n]*", "", text)     # trailing comments
    text = re.sub(r",(\s*[}\]])", r"\1", text)          # trailing commas
    d = json.loads(text)
    for params in parser_params(d):
        params["udp_sinks"] = {"signalsearch": {"address": "127.0.0.1", "port": udp_port}}
        params["save_files"] = False
    return d


PARSERS = ("inmarsat_stdc_parser", "inmarsat_aero_parser")


def parser_params(d: dict):
    """The parameter dicts of the Inmarsat parser steps (SatDump 1.2: {module: params};
    newer: {"module": name, "parameters": params})."""
    out = []
    for p in d.values():
        for step in p.get("work", {}).values():
            if not isinstance(step, dict):
                continue
            if step.get("module") in PARSERS:
                out.append(step.setdefault("parameters", {}))
            for name in PARSERS:
                if isinstance(step.get(name), dict):
                    out.append(step[name])
    return out


def _free_udp_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class SatDumpDecoder:
    """One Inmarsat channel -> SatDump -> messages. feed_iq() takes the receiver's complex baseband."""

    def __init__(self, vfo, mode, exe, on_message, on_event=None):
        self.vfo, self.mode, self.on_message = vfo, mode, on_message
        self.on_event = on_event or (lambda *a: None)
        self.pipeline = INMARSAT[mode][0]
        self.tmp = tempfile.mkdtemp(prefix="ss-satdump-")
        self.out_port = _free_udp_port()
        self.in_port = _free_udp_port()
        os.makedirs(os.path.join(self.tmp, "pipelines"))
        with open(os.path.join(self.tmp, "pipelines", "SignalSearch.json"), "w") as f:
            json.dump(_pipelines_json(None, self.out_port), f, indent=1)
        # SatDump reads ./settings.json first: don't fetch satellite TLEs at start-up (they aren't
        # needed here, and a slow download would hold up decoding for a minute or more)
        with open(os.path.join(self.tmp, "settings.json"), "w") as f:
            json.dump({"satdump_general": {"tle_update_interval": {"value": "Never"}}}, f)
        self.rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rx.bind(("127.0.0.1", self.out_port))
        self.rx.settimeout(0.5)
        self.tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        args = [exe, "live", self.pipeline, os.path.join(self.tmp, "out"), "--source", "net_source",
                "--mode", "udp", "--port", str(self.in_port), "--samplerate", str(int(IQ_RATE)),
                "--frequency", str(int(vfo.freq))]
        log.info("starting %s (in %s)", " ".join(args), self.tmp)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # SatDump reads ./pipelines instead of its own when that folder exists
        self.proc = subprocess.Popen(args, cwd=self.tmp, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, creationflags=flags)
        self.running = True
        self.info = dict(messages=0, pipeline=self.pipeline)
        self.errors = []
        self.ready = threading.Event()     # set once SatDump's pipeline is running
        self.rs = None
        self.fs_in = None
        self.buf = np.zeros(0, np.complex64)
        threading.Thread(target=self._receiver, daemon=True).start()
        threading.Thread(target=self._log, daemon=True).start()

    def feed_iq(self, iq):
        fs = getattr(self.vfo, "fsd", None)
        if not self.running or not fs or not len(iq):
            return
        if self.rs is None or fs != self.fs_in:
            self.rs, self.fs_in = Rational.for_rates(fs, IQ_RATE), fs
        x = self.rs.process(iq.astype(np.complex64))
        self.buf = np.concatenate([self.buf, x])
        n = 4096                                    # 32 kB datagrams
        while len(self.buf) >= n:
            chunk, self.buf = self.buf[:n], self.buf[n:]
            try:
                self.tx.sendto(chunk.astype(np.complex64).tobytes(), ("127.0.0.1", self.in_port))
            except OSError:
                pass

    def _receiver(self):
        while self.running:
            try:
                data, _ = self.rx.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                d = json.loads(data.decode("utf-8", "replace"))
            except ValueError:
                continue
            m = summarize_satdump(d, self.mode, self.vfo.freq)
            if m:
                self.info["messages"] += 1
                self.info["last"] = m.get("title", "")[:40]
                self.on_message(m)

    def _log(self):
        for raw in iter(self.proc.stdout.readline, b""):
            t = re.sub(r"\x1b\[[0-9;]*m", "", raw.decode("utf-8", "replace")).strip()
            if not t:
                continue
            if "Start processing" in t:
                self.ready.set()
            mm = re.search(r"SNR : ([-\d.]+)dB", t)
            if mm:
                self.info["snr"] = round(float(mm.group(1)), 1)
            mm = re.search(r"Viterbi BER : ([\d.]+)%%?, Lock : (\w+)", t)
            if mm:
                self.info["ber"], self.info["lock"] = round(float(mm.group(1)), 1), mm.group(2)
            if "Invalid CRC" in t:
                self.info["bad_frames"] = self.info.get("bad_frames", 0) + 1
            if "(E)" in t and not any(b in t for b in ("AVX", "xtension plugin", "TLE", "Invalid CRC")):
                self.errors = (self.errors + [t[-200:]])[-10:]
        self.running = False

    def stop(self):
        self.running = False
        try:
            self.proc.terminate()
            self.proc.wait(5)
        except Exception:
            self.proc.kill()
        for s in (self.rx, self.tx):
            try:
                s.close()
            except Exception:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)


def _walk(d, path=()):
    if isinstance(d, dict):
        for k, v in d.items():
            yield path + (k,), v
            yield from _walk(v, path + (k,))
    elif isinstance(d, list):
        for i, v in enumerate(d):
            yield from _walk(v, path + (i,))


def summarize_satdump(d: dict, mode: str, freq=None) -> dict | None:
    m = dict(src="aero" if mode.startswith("AERO") else "stdc", t=time.time(), freq=freq, raw=d)
    texts = []
    for path, v in _walk(d):
        k = str(path[-1])
        if k == "acars" and isinstance(v, dict):
            m.update(reg=(v.get("reg") or "").lstrip("."), flight=v.get("flight"), label=v.get("label"),
                     text=(v.get("msg_text") or "").strip())
        elif k in ("message", "msg_text") and isinstance(v, str) and v.strip():
            texts.append(v.strip())
        elif k in ("pkt_name", "msg_name") and isinstance(v, str):
            m["title"] = v
        elif k in ("sat_name", "satellite") and isinstance(v, str):
            m["sat"] = v
        elif k in ("les_name", "les") and isinstance(v, str):
            m["les"] = v
        elif k == "priority" and isinstance(v, str):
            m["priority"] = v
        elif k in ("lat", "latitude") and isinstance(v, (int, float)) and "lat" not in m:
            m["lat"] = v
        elif k in ("lon", "longitude") and isinstance(v, (int, float)) and "lon" not in m:
            m["lon"] = v
        elif k == "timestamp" and isinstance(v, (int, float)):
            m["t"] = float(v)
    if texts and not m.get("text"):
        m["text"] = max(texts, key=len)
    if "lat" in m and "lon" not in m:
        del m["lat"]
    m.pop("raw", None)
    return m if (m.get("text") or m.get("title") or m.get("reg")) else None


# ------------------------------------------------------------------ Iridium
IRA = re.compile(r"^IRA: \S+ (\S+) .*?sat:(\d+) beam:(\d+).*?pos=\(([+-][\d.]+)/([+-][\d.]+)\) alt=(-?\d+)")
MSG = re.compile(r"^MSG: .*?ric:(\d+) fmt:(\d+).*?TXT: (.*)$")


def parse_iridium_line(line: str):
    m = IRA.match(line)
    if m:
        alt = int(m.group(6))
        return dict(kind="ira", sat=int(m.group(2)), beam=int(m.group(3)), lat=float(m.group(4)),
                    lon=float(m.group(5)), alt_km=alt, beam_pos=alt < 100)
    m = MSG.match(line)
    if m:
        return dict(kind="pager", ric=int(m.group(1)), fmt=int(m.group(2)), text=m.group(3).strip())
    return None


class IridiumDecoder:
    """Raw IQ -> iridium-extractor -> iridium-parser.py -> ring alerts / pager / ACARS."""

    def __init__(self, extractor, toolkit, center, rate, on_message, on_sat):
        self.on_message, self.on_sat = on_message, on_sat
        py = sys.executable or "python3"
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.ext = subprocess.Popen([extractor, "-c", str(int(center)), "-r", str(int(rate)), "-f", "cf32_le", "-"],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    creationflags=flags)
        self.par = subprocess.Popen([py, "-u", os.path.join(toolkit, "iridium-parser.py"), "--harder"],
                                    stdin=self.ext.stdout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    cwd=toolkit, creationflags=flags)
        self.ext.stdout.close()
        self.acars = subprocess.Popen([py, "-u", os.path.join(toolkit, "reassembler.py"), "-m", "acars", "-a", "json"],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      cwd=toolkit, creationflags=flags)
        self.running = True
        self.q = queue.Queue(maxsize=64)
        self.info = dict(frames=0, ira=0, pager=0, acars=0)
        self.errors = []
        self.ready = threading.Event()     # set when GNU Radio's flowgraph has started
        for fn in (self._writer, self._reader, self._acars_reader, self._stderr):
            threading.Thread(target=fn, daemon=True).start()

    def feed(self, x):
        if not self.running:
            return
        try:
            self.q.put_nowait(x.astype(np.complex64).tobytes())
        except queue.Full:
            pass

    def _writer(self):
        while self.running:
            try:
                b = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.ext.stdin.write(b)
            except (BrokenPipeError, OSError, ValueError):
                self.running = False

    def _reader(self):
        for raw in iter(self.par.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip("\n")
            self.info["frames"] += 1
            if line.startswith("IDA:"):
                try:
                    self.acars.stdin.write((line + "\n").encode())
                    self.acars.stdin.flush()
                except (BrokenPipeError, OSError, ValueError):
                    pass
            p = parse_iridium_line(line)
            if not p:
                continue
            if p["kind"] == "ira":
                self.info["ira"] += 1
                self.on_sat(p)
            else:
                self.info["pager"] += 1
                self.on_message(dict(src="iridium", t=time.time(), title=f"Pager RIC {p['ric']}", text=p["text"]))

    def _acars_reader(self):
        for raw in iter(self.acars.stdout.readline, b""):
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            self.info["acars"] += 1
            a = d.get("acars") or d
            self.on_message(dict(src="iridium", t=time.time(), reg=(a.get("reg") or a.get("tail") or "").lstrip("."),
                                 flight=a.get("flight"), label=a.get("label"),
                                 text=(a.get("msg_text") or a.get("text") or "").strip(), title="ACARS over Iridium"))

    def _stderr(self):
        for raw in iter(self.ext.stderr.readline, b""):
            t = raw.decode("utf-8", "replace").strip()
            if not t:
                continue
            self.ready.set()
            if "|" in t and "/s" in t:                 # periodic stats line
                self.info["status"] = t[-120:]
                mm = re.search(r"\bok:\s+(\d+)\s+\|", t)
                if mm:
                    self.info["bursts"] = int(mm.group(1))
            elif "WARNING" not in t:
                self.errors = (self.errors + [t[-200:]])[-10:]

    def stop(self):
        self.running = False
        for p in (self.ext, self.par, self.acars):
            try:
                if p.stdin:
                    p.stdin.close()
            except Exception:
                pass
            try:
                p.terminate()
                p.wait(3)
            except Exception:
                p.kill()
