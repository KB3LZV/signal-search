"""Bridges to external digital-voice decoders.

* DSD-FME  (DMR, P25 Phase 1, YSF, NXDN, D-STAR): discriminator audio in on stdin
  (48 kHz s16le), decoded voice out over UDP (8 kHz s16le, mono or stereo).
* FreeDV   (codec2 `freedv_rx`): 8 kHz SSB audio in on stdin, 8 kHz speech out on stdout.

Only unencrypted voice is played. Encrypted calls stay silent.
"""
from __future__ import annotations

import logging
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

import numpy as np

from ..dsp.filters import Rational

log = logging.getLogger("decoders")

DSD_FLAGS = {"DMR": ("-fs", 2), "P25": ("-f1", 1), "YSF": ("-fy", 1), "NXDN": ("-fi", 1),
             "NXDN96": ("-fn", 1), "DSTAR": ("-fd", 1), "DIGAUTO": ("-fa", 2)}

EVENT_PATTERNS = [
    ("tg", re.compile(r"\bTG[T]?[=: ]+(\d+)", re.I)),
    ("src", re.compile(r"\bSRC[=: ]+(\d+)", re.I)),
    ("cc", re.compile(r"\bCC[=: ]+(\d+)", re.I)),
    ("nac", re.compile(r"\bNAC[=: ]+([0-9A-F]{3})", re.I)),
    ("ran", re.compile(r"\bRAN[=: ]+(\d+)", re.I)),
    ("call", re.compile(r"\b(?:MY|UR|RPT1|RPT2|CSD)[=: ]+([A-Z0-9/ ]{3,8})", re.I)),
    ("enc", re.compile(r"\b(ENC|Encrypted|ALG)\b", re.I)),
    ("sync", re.compile(r"\bsync:\s*(\d)")),                 # freedv_rx -v
    ("snr", re.compile(r"\bsnr:\s*(-?[\d.]+)\s*dB")),
]


IS_WINDOWS = sys.platform.startswith("win")
# hide the console window decoders would otherwise open on Windows
POPEN_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0


def _windows_candidates(name):
    base = os.path.join(os.environ.get("LOCALAPPDATA", ""), "SignalSearch")
    out = []
    for sub in ("dsd-fme", "freedv", "bin"):
        root = os.path.join(base, sub)
        if os.path.isdir(root):
            for dirpath, _, files in os.walk(root):
                if f"{name}.exe" in files:
                    out.append(os.path.join(dirpath, f"{name}.exe"))
    return out


def find_tool(name: str, configured: str | None = None) -> str | None:
    cands = [configured, shutil.which(name), f"/usr/local/bin/{name}", os.path.expanduser(f"~/.local/bin/{name}")]
    if IS_WINDOWS:
        cands += _windows_candidates(name)
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


class _Base:
    def __init__(self, vfo, on_event):
        self.vfo = vfo
        self.on_event = on_event
        self.proc = None
        self.running = False
        self.info = {}
        self.lines = []
        self.q = queue.Queue(maxsize=64)

    def _writer(self):
        while self.running:
            try:
                b = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.proc.stdin.write(b)
            except (BrokenPipeError, ValueError, OSError):
                self.running = False

    def _put(self, b: bytes):
        if not self.running:
            return
        try:
            self.q.put_nowait(b)
        except queue.Full:
            pass

    def _stderr_reader(self):
        for raw in iter(self.proc.stderr.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            line = re.sub(r"\x1b\[[0-9;]*m", "", line)
            self.lines = (self.lines + [line])[-50:]
            changed = {}
            for key, rx in EVENT_PATTERNS:
                m = rx.search(line)
                if m:
                    val = True if key == "enc" else m.group(1).strip()
                    if self.info.get(key) != val:
                        changed[key] = val
            if changed:
                self.info.update(changed)
                self.info["t"] = time.time()
            self.on_event(self.vfo, dict(line=line[:200], info=dict(self.info)))
        self.running = False

    def stop(self):
        self.running = False
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.terminate()
                self.proc.wait(2)
            except Exception:
                self.proc.kill()


class DSDDecoder(_Base):
    def __init__(self, vfo, mode: str, on_event, exe: str, record_dir: str | None = None):
        super().__init__(vfo, on_event)
        flag, self.channels = DSD_FLAGS[mode]
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.udp.settimeout(0.5)
        port = self.udp.getsockname()[1]
        args = [exe, flag, "-i", "-", "-s", "48000", "-o", f"udp:127.0.0.1:{port}", "-g", "0"]
        if record_dir:
            os.makedirs(record_dir, exist_ok=True)
            args += ["-7", record_dir, "-P"]
        log.info("starting %s", " ".join(args))
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, bufsize=0, creationflags=POPEN_FLAGS,
                                     cwd=os.path.dirname(exe))
        self.running = True
        self.rs = Rational(3, 2)   # 8 kHz -> 12 kHz
        threading.Thread(target=self._stderr_reader, daemon=True).start()
        threading.Thread(target=self._writer, daemon=True).start()
        threading.Thread(target=self._udp_reader, daemon=True).start()

    def feed(self, audio: np.ndarray):
        self._put(np.clip(audio * 16000, -32767, 32767).astype("<i2").tobytes())

    def _udp_reader(self):
        while self.running:
            try:
                data, _ = self.udp.recvfrom(65536)
            except socket.timeout:
                continue
            except OSError:
                break
            s = np.frombuffer(data[: len(data) // 2 * 2], "<i2").astype(np.float32) / 32768.0
            if self.channels == 2 and len(s) % 2 == 0:
                s = 0.5 * (s[0::2] + s[1::2]) * 2.0
            self.vfo.push_decoded(self.rs.process(s))
        self.udp.close()


class FreeDVDecoder(_Base):
    def __init__(self, vfo, fdv_mode: str, on_event, exe: str):
        super().__init__(vfo, on_event)
        args = [exe, fdv_mode, "-", "-", "-v"]
        log.info("starting %s", " ".join(args))
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, bufsize=0, creationflags=POPEN_FLAGS)
        self.running = True
        self.rs = Rational(3, 2)
        threading.Thread(target=self._stderr_reader, daemon=True).start()
        threading.Thread(target=self._writer, daemon=True).start()
        threading.Thread(target=self._stdout_reader, daemon=True).start()

    def feed(self, audio):
        self._put(np.clip(audio * 12000, -32767, 32767).astype("<i2").tobytes())

    def _stdout_reader(self):
        while self.running:
            data = self.proc.stdout.read(640)
            if not data:
                break
            s = np.frombuffer(data[: len(data) // 2 * 2], "<i2").astype(np.float32) / 32768.0
            self.vfo.push_decoded(self.rs.process(s) * 1.5)


def status(cfg) -> dict:
    d = cfg.get("decoders", {})
    return dict(dsd=find_tool("dsd-fme", d.get("dsd_path")),
                freedv=find_tool("freedv_rx", d.get("freedv_path")),
                direwolf=find_tool("direwolf", d.get("direwolf_path")),
                jt9=find_tool("jt9", d.get("jt9_path")),
                wsprd=find_tool("wsprd", d.get("wsprd_path")),
                js8=find_tool("js8", d.get("js8_path")))
