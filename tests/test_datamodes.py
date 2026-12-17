"""Data-mode tests.

Always run (pure Python):
  * APRS packet parser (positions, compressed, Mic-E, objects, messages, weather)
  * PSK31 and RTTY decoders, end to end through the receiver from an IQ recording

Run when the tools are installed (install.sh does it):
  * APRS: Dire Wolf's gen_packets makes real AFSK packets, which are FM-modulated into an IQ
    recording and played through an APRS receiver -> the stations must appear
  * FT8: ft8sim makes a real transmission, played through a USB receiver lined up with the
    15-second UTC slot -> jt9 must decode it
  * JT65 / WSPR: simulator output decoded by the slot decoder

    python3 tests/test_datamodes.py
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
from signalsearch.datamodes import aprs  # noqa: E402
from signalsearch.datamodes.textmodes import psk31_encode, rtty_encode  # noqa: E402
from signalsearch.datamodes.wsjt import SlotDecoder, parse_message  # noqa: E402
from signalsearch.engine import Engine  # noqa: E402

results = []
REQUIRE = os.environ.get("REQUIRE_DATAMODE_TOOLS") == "1"


def check(name, ok, detail=""):
    ok = bool(ok)
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}", flush=True)


def skip(name, why):
    if REQUIRE:
        check(name, False, f"({why})")
    else:
        print(f"[SKIP] {name} ({why})", flush=True)


def write_iq(path, iq, fs):
    s = np.empty(2 * len(iq), np.int16)
    s[0::2] = np.clip(iq.real * 32767, -32767, 32767)
    s[1::2] = np.clip(iq.imag * 32767, -32767, 32767)
    with wave.open(path, "wb") as w:
        w.setnchannels(2), w.setsampwidth(2), w.setframerate(int(fs)), w.writeframes(s.tobytes())


def run_receiver(tmp, path, freq, mode, secs, **kw):
    got = dict(text="", aprs=[], wsjt=[], errors=[])

    def emit(kind, p):
        if kind == "text":
            got["text"] += p["text"]
        elif kind == "aprs":
            got["aprs"].append(p)
        elif kind == "wsjt":
            got["wsjt"] += p["decodes"]
        elif kind == "event" and p.get("level") == "error":
            got["errors"].append(p["text"])

    cfg = Config(os.path.join(tmp, "config.json"))
    cfg.data["recordings_dir"] = os.path.join(tmp, "rec")
    eng = Engine(cfg, emit)
    eng.start({"kind": "file", "path": path})
    try:
        eng.create_vfo(freq, mode, **kw)
        time.sleep(secs)
    finally:
        eng.stop()
        for x in list(eng.vfos.values()):
            eng.delete_vfo(x.id)
    got["engine"] = eng
    return got


# ---------------------------------------------------------------- APRS parser
def test_aprs_parser():
    p = aprs.parse("KB3LZV-9>APRS,WIDE1-1:!3900.50N/07630.25W>090/045/A=000150 Heading home")
    check("APRS uncompressed position", p and abs(p["lat"] - 39.008333) < 1e-4 and abs(p["lon"] + 76.504167) < 1e-4
          and p["course"] == 90 and p.get("alt_m") and abs(p["alt_m"] - 45.7) < 0.5, str(p and {k: p.get(k) for k in ("lat", "lon", "course", "alt_m")}))
    p = aprs.parse("N0CALL>APRS:=/5L!!<*e7>7P[")
    check("APRS compressed position", p and abs(p["lat"] - 49.5) < 0.01 and abs(p["lon"] + 72.75) < 0.01,
          str(p and (p.get("lat"), p.get("lon"))))
    p = aprs.parse("K3MIC>SV2P1Q,WIDE2-1:`dEBl\"_>/`\"4)}_%")
    check("APRS Mic-E", p and abs(p["lat"] - (36 + 20.11 / 60)) < 0.002 and abs(p["lon"] + (72 + 41.38 / 60)) < 0.002
          and p.get("course") == 267 and p.get("alt_m") == 18,
          str(p and (p.get("lat"), p.get("lon"), p.get("course"), p.get("alt_m"))))
    p = aprs.parse("W3XYZ>APRS:;LEADER   *092345z3900.00N/07600.00W>088/036")
    check("APRS object", p and p["type"] == "object" and p["name"] == "LEADER" and abs(p["lat"] - 39.0) < 1e-6)
    p = aprs.parse("W3XYZ>APRS::KB3LZV   :Hello from the bay{12")
    check("APRS message", p and p["type"] == "message" and p["to"] == "KB3LZV" and p["text"].startswith("Hello"),
          str(p and (p.get("to"), p.get("text"))))
    p = aprs.parse("KB3LZV>APRS:@092345z3900.50N/07630.25W_090/005g010t045r000p000P000h50b10132")
    w = p and p.get("weather") or {}
    check("APRS weather", w.get("temp_f") == 45 and w.get("humidity") == 50, str(w))
    st = aprs.Stations()
    st.add(aprs.parse("KB3LZV-9>APRS:!3900.50N/07630.25W>"))
    s = st.add(aprs.parse("KB3LZV-9>APRS:!3901.50N/07630.25W>"))
    check("APRS station keeps its track", len(s["track"]) == 2 and s["count"] == 2)


# ---------------------------------------------------------------- PSK31 / RTTY
def test_text_modes(tmp):
    fs, center = 48000, 14.000e6
    rng = np.random.default_rng(2)
    msg = "CQ CQ DE KB3LZV KB3LZV PSE K\n"
    sig = psk31_encode(msg, fs, freq=0.0, lead_s=1.5)
    off = 7300.0                                           # 14.0073 MHz
    n = np.arange(len(sig))
    iq = sig * np.exp(2j * np.pi * (off + 9.0) * n / fs) * 0.2         # 9 Hz tuning error for the AFC
    iq += (rng.standard_normal(len(iq)) + 1j * rng.standard_normal(len(iq))) * 0.01
    path = os.path.join(tmp, f"psk_{int(center)}Hz_IQ.wav")
    write_iq(path, iq, fs)
    got = run_receiver(tmp, path, center + off, "PSK31", len(iq) / fs + 1.5)
    check("PSK31 decodes through the receiver", "KB3LZV KB3LZV" in got["text"], repr(got["text"][-60:]))

    msg = "RYRYRY CQ DE KB3LZV FM19 73"
    sig = rtty_encode(msg, fs, freq=0.0, lead_s=1.5)
    n = np.arange(len(sig))
    iq = sig * np.exp(2j * np.pi * (off - 15.0) * n / fs) * 0.2
    iq += (rng.standard_normal(len(iq)) + 1j * rng.standard_normal(len(iq))) * 0.01
    path = os.path.join(tmp, f"rtty_{int(center)}Hz_IQ.wav")
    write_iq(path, iq, fs)
    got = run_receiver(tmp, path, center + off, "RTTY", len(iq) / fs + 1.5)
    check("RTTY decodes through the receiver", "CQ DE KB3LZV FM19 73" in got["text"], repr(got["text"][-60:]))


# ---------------------------------------------------------------- APRS over RF
def test_aprs_rf(tmp):
    if not (decoders.find_tool("direwolf") and shutil.which("gen_packets")):
        skip("APRS over RF (Dire Wolf)", "direwolf / gen_packets not installed")
        return
    txt = os.path.join(tmp, "pk.txt")
    with open(txt, "w") as f:
        f.write("KB3LZV-9>APDW16,WIDE1-1:!3900.50N/07630.25W>Signal Search test\n")
        f.write("W3ABC>APRS,WIDE2-1::KB3LZV   :Test message{01\n")
        f.write("W3ABC>APRS:;TESTOBJ  *092345z3901.00N/07631.00WK\n")
    wav = os.path.join(tmp, "pk.wav")
    subprocess.run(["gen_packets", "-r", "48000", "-o", wav, txt], check=True, capture_output=True)
    with wave.open(wav) as w:
        a = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
    fs = 48000
    a = np.concatenate([np.zeros(fs), a / (np.abs(a).max() + 1e-9), np.zeros(fs)])
    a = signal.lfilter(*signal.butter(1, 3000, fs=fs), a)          # a little transmitter roll-off
    off = 10000.0
    ph = 2 * np.pi * np.cumsum(off + 3000.0 * a) / fs                 # FM, 3 kHz deviation
    rng = np.random.default_rng(5)
    iq = np.exp(1j * ph) * 0.2 + (rng.standard_normal(len(a)) + 1j * rng.standard_normal(len(a))) * 0.01
    center = 144.38e6
    path = os.path.join(tmp, f"aprs_{int(center)}Hz_IQ.wav")
    write_iq(path, iq, fs)
    got = run_receiver(tmp, path, center + off, "APRS", len(iq) / fs + 3)
    calls = {p["pkt"]["src"] for p in got["aprs"]}
    check("APRS decoder ran without errors", not got["errors"], str(got["errors"]))
    check("APRS packets decoded over FM", {"KB3LZV-9", "W3ABC"} <= calls, str(sorted(calls)))
    st = got["engine"].aprs.stations.get("KB3LZV-9", {})
    check("APRS station has a position for the map", abs(st.get("lat", 0) - 39.008333) < 1e-3, str(st.get("lat")))
    check("APRS object and message parsed",
          "TESTOBJ" in got["engine"].aprs.stations and got["engine"].aprs.messages, "")


# ---------------------------------------------------------------- WSJT-X modes
def _sim(tmp, args, files=None):
    d = tempfile.mkdtemp(dir=tmp)
    for name, text in (files or {}).items():
        with open(os.path.join(d, name), "w") as f:
            f.write(text)
    subprocess.run(args, check=True, capture_output=True, cwd=d)
    wavs = sorted(f for f in os.listdir(d) if f.endswith(".wav"))
    with wave.open(os.path.join(d, wavs[0])) as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


class _V:
    freq = 14.074e6


def _slot_decode(mode, exe, audio, dial=14.074e6):
    out = []
    v = _V()
    v.freq = dial
    d = SlotDecoder(v, mode, exe, lambda vfo, dec, info: out.extend(dec), lambda *a: None)
    d.running = False                    # no wall-clock thread: decode this one slot now
    n = int(d.period * 12000)
    pcm = np.zeros(n, np.int16)
    a = (audio[:n] * 20000).astype(np.int16)
    pcm[:len(a)] = a
    d._decode(pcm, time.time() // d.period * d.period)
    d.stop()
    return out


def test_wsjt(tmp):
    jt9 = decoders.find_tool("jt9")
    if not (jt9 and shutil.which("ft8sim")):
        skip("FT8/FT4/JT65 decoding (WSJT-X)", "jt9 / ft8sim not installed")
        return
    check("message parser finds call and grid",
          parse_message("CQ POTA KB3LZV FM19") == dict(cq=True, call="KB3LZV", grid="FM19"))

    a = _sim(tmp, ["jt65sim", "-m", "A", "-n", "3", "-d", "0", "-s", "\\-15", "-f", "1"])
    dec = _slot_decode("JT65", jt9, a)
    check("JT65 slot decoded", len(dec) > 0, f"{len(dec)} decodes, e.g. {dec[0]['msg'] if dec else '-'}")
    if shutil.which("wsprsim") and decoders.find_tool("wsprd"):
        d = tempfile.mkdtemp(dir=tmp)
        c2 = os.path.join(d, "000000_0000.c2")
        subprocess.run(["wsprsim", "-o", c2, "-s", "-20", "KB3LZV FM19 37"], capture_output=True, cwd=d)
        r = subprocess.run([decoders.find_tool("wsprd"), "-a", d, c2], capture_output=True, text=True, cwd=d)
        v = _V()
        v.freq = 14.0956e6
        sd = SlotDecoder.__new__(SlotDecoder)
        sd.tool, sd.mode, sd.vfo = "wsprd", "WSPR", v
        dec = sd.parse(r.stdout, time.time(), v.freq)
        ok = any(x.get("call") == "KB3LZV" and x.get("grid") == "FM19" for x in dec)
        check("WSPR slot decoded", ok, str([x["msg"] for x in dec]))

    # FT8 end to end through the receiver, lined up with the real 15-second UTC slot
    ft8 = _sim(tmp, ["ft8sim", "CQ KB3LZV FM19", "1500", "0", "0", "0", "1", "-10"])
    fs = 48000
    au = signal.resample_poly(ft8, 4, 1)
    lead = 1.0
    au = np.concatenate([np.zeros(int(lead * fs)), au, np.zeros(fs * 2)])
    off = 5000.0
    iq = signal.hilbert(au) * np.exp(2j * np.pi * off * np.arange(len(au)) / fs) * 0.3
    rng = np.random.default_rng(9)
    iq += (rng.standard_normal(len(iq)) + 1j * rng.standard_normal(len(iq))) * 0.003
    center = 14.069e6
    path = os.path.join(tmp, f"ft8_{int(center)}Hz_IQ.wav")
    write_iq(path, iq, fs)
    # start the file so its second 1.0 lands on a slot boundary
    now = time.time()
    wait = (15 - (now % 15) - lead) % 15
    time.sleep(wait)
    got = run_receiver(tmp, path, center + off, "FT8", 15 + lead + 6)
    hit = [d for d in got["wsjt"] if d.get("call") == "KB3LZV"]
    check("FT8 decodes through the receiver", bool(hit),
          f"{hit[0]['msg']} SNR {hit[0]['snr']} df {hit[0]['df']} grid {hit[0].get('grid')}" if hit
          else f"decodes={[d['msg'] for d in got['wsjt']]} errors={got['errors']}")
    if hit:
        check("FT8 decode has a map position from its grid", hit[0].get("lat") is not None)


if __name__ == "__main__":
    tmp = tempfile.mkdtemp()
    try:
        test_aprs_parser()
        test_text_modes(tmp)
        test_aprs_rf(tmp)
        test_wsjt(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{sum(results)}/{len(results)} checks passed")
    sys.exit(0 if all(results) else 1)
