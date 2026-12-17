"""End-to-end digital voice tests (run after scripts/install-decoders.sh):

  * FreeDV: makes a real FreeDV 700D transmission with freedv_tx, puts it on the air as USB in an IQ
    recording, plays that through Signal Search's receiver chain in FREEDV mode and checks the
    modem syncs and decoded speech comes out.
  * DSD-FME: checks every DSD mode starts, accepts audio and keeps running.

    python3 tests/test_decoders.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import wave

import numpy as np
from scipy import signal

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from signalsearch import decoders  # noqa: E402
from signalsearch.config import Config  # noqa: E402
from signalsearch.engine import Engine  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}", flush=True)


def synth_speech(fs=8000, secs=10):
    t = np.arange(int(fs * secs)) / fs
    ph = 2 * np.pi * (120 * t - 30 / (2 * np.pi * 0.5) * np.cos(2 * np.pi * 0.5 * t))
    a = sum((0.5 / k) * np.sin(k * ph) for k in range(1, 15)) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))
    return (a / np.abs(a).max() * 12000).astype("<i2")


def make_engine(tmp, emit):
    cfg = Config(os.path.join(tmp, "config.json"))
    cfg.data["recordings_dir"] = os.path.join(tmp, "rec")
    return Engine(cfg, emit)


def test_freedv(tmp):
    tx = decoders.find_tool("freedv_tx")
    rx = decoders.find_tool("freedv_rx")
    if not (tx and rx):
        check("FreeDV installed", False, "(freedv_tx / freedv_rx not found)")
        return
    check("FreeDV installed", True, rx)
    sp, mod = os.path.join(tmp, "speech.raw"), os.path.join(tmp, "modem.raw")
    synth_speech().tofile(sp)
    subprocess.run([tx, "700D", sp, mod], check=True, capture_output=True)
    modem = np.fromfile(mod, "<i2").astype(np.float32) / 32768.0
    check("freedv_tx made a 700D signal", len(modem) > 8000 * 5, f"{len(modem) / 8000:.1f} s")

    # put it on the air: USB at 14.005 MHz, receiver centred on 14.000 MHz, 48 kHz IQ, some noise
    fs, off = 48000, 5000.0
    up = signal.resample_poly(modem, 6, 1)
    pad = np.zeros(fs // 2, np.float32)
    up = np.concatenate([pad, up, pad])
    iq = signal.hilbert(up) * np.exp(2j * np.pi * off * np.arange(len(up)) / fs) * 0.25
    rng = np.random.default_rng(1)
    iq = iq + (rng.standard_normal(len(iq)) + 1j * rng.standard_normal(len(iq))) * 0.002
    path = os.path.join(tmp, "freedv_14000000Hz_IQ.wav")
    s = np.empty(2 * len(iq), np.int16)
    s[0::2] = np.clip(iq.real * 32767, -32767, 32767)
    s[1::2] = np.clip(iq.imag * 32767, -32767, 32767)
    with wave.open(path, "wb") as w:
        w.setnchannels(2), w.setsampwidth(2), w.setframerate(fs), w.writeframes(s.tobytes())

    audio, lines, errors = [], [], []

    def emit(kind, p):
        if kind == "audio":
            audio.append(np.frombuffer(p[2], "<i2"))
        elif kind == "decoder":
            lines.append(p.get("line", ""))
        elif kind == "event" and p.get("level") == "error":
            errors.append(p["text"])

    eng = make_engine(tmp, emit)
    eng.start({"kind": "file", "path": path})
    try:
        v = eng.create_vfo(14.0e6 + off, "FREEDV")
        time.sleep(len(iq) / fs + 3)
        info = dict(v.dec_info)
    finally:
        eng.stop()
        for x in list(eng.vfos.values()):
            eng.delete_vfo(x.id)
    check("FreeDV decoder ran without errors", not errors, str(errors))
    synced = any("sync: 1" in ln for ln in lines) or str(info.get("sync")) == "1"
    check("FreeDV 700D modem synced through the receiver chain", synced,
          f"(last: {lines[-1] if lines else 'no decoder output'})")
    a = np.concatenate(audio).astype(np.float32) / 32768 if audio else np.zeros(1)
    rms = float(np.sqrt(np.mean(a ** 2)))
    check("decoded FreeDV speech reached the audio output", rms > 0.01, f"rms={rms:.3f}")


def test_dsd(tmp):
    exe = decoders.find_tool("dsd-fme")
    if not exe:
        check("DSD-FME installed", False, "(dsd-fme not found)")
        return
    check("DSD-FME installed", True, exe)
    errors = []

    def emit(kind, p):
        if kind == "event" and p.get("level") == "error":
            errors.append(p["text"])

    eng = make_engine(tmp, emit)
    eng.start({"kind": "demo", "center": 146.7e6})
    try:
        v = eng.create_vfo(146.94e6, "NFM")
        for mode in ("DMR", "P25", "YSF", "NXDN", "NXDN96", "DSTAR", "DIGAUTO"):
            eng.update_vfo(v.id, mode=mode)
            time.sleep(2.5)
            ok = v.decoder is not None and v.decoder.running and v.decoder.proc.poll() is None
            check(f"DSD-FME runs in {mode} mode", ok and not errors,
                  "" if ok else f"exit={v.decoder.proc.poll() if v.decoder else None} {errors}")
    finally:
        eng.stop()
        for x in list(eng.vfos.values()):
            eng.delete_vfo(x.id)


if __name__ == "__main__":
    tmp = tempfile.mkdtemp()
    try:
        test_freedv(tmp)
        test_dsd(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{sum(results)}/{len(results)} checks passed")
    sys.exit(0 if results and all(results) else 1)
