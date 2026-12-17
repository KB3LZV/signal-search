"""SATCOM tests (Inmarsat STD-C / Aero through SatDump, Iridium through gr-iridium + iridium-toolkit).

Always run (pure Python):
  * Iridium ring-alert and pager lines (the formats iridium-toolkit documents) -> satellites, beams, text
  * SatDump JSON (STD-C EGC message, Aero ACARS) -> message summaries
  * The L-band monitors are refused, with a reason, on a radio that can't tune 1.5-1.6 GHz

Run when the tools are installed (install.sh builds them):
  * SatDump's own Inmarsat pipeline file is rewritten with UDP output (comments and all)
  * SatDump starts in live mode on the network source and accepts the receiver's IQ over UDP
  * gr-iridium's synthetic Iridium burst, fed on stdin, is found by iridium-extractor and the frames
    flow on through iridium-parser.py

    python3 tests/test_satcom.py
"""
import glob
import os
import shutil
import sys
import tempfile
import time

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from signalsearch.config import Config  # noqa: E402
from signalsearch.datamodes import satcom  # noqa: E402
from signalsearch.engine import Engine  # noqa: E402

results = []
REQUIRE = os.environ.get("REQUIRE_SATCOM_TOOLS") == "1"


def check(name, ok, detail=""):
    ok = bool(ok)
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}", flush=True)


def skip(name, why):
    if REQUIRE:
        check(name, False, f"({why})")
    else:
        print(f"[SKIP] {name} ({why})", flush=True)


def test_parsers():
    p = satcom.parse_iridium_line("IRA: p-1713996046-e000 000001278.7213 1626270080 95% -68.40|-117.34|18.59 120 DL "
                                  "sat:016 beam:37 xyz=(+1396,+0711,+0862) pos=(+28.82/+026.99) alt=797 RAI:48 ?10 bc_sb:07 "
                                  "P01: PAGE(tmsi:113dbaf8 msc_id:02) {OK} FILL=10")
    check("Iridium ring alert -> satellite position", p and p["sat"] == 16 and p["lat"] == 28.82 and p["lon"] == 26.99
          and p["alt_km"] == 797 and not p["beam_pos"], str(p))
    p = satcom.parse_iridium_line("IRA: p-1713996046-e000 000001278.7213 1626270080 95% -68.40|-117.34|18.59 120 DL "
                                  "sat:016 beam:37 xyz=(+1396,+0711,+0862) pos=(+38.10/-076.60) alt=002 RAI:48")
    check("Iridium ring alert near the ground -> beam position", p and p["beam_pos"] and p["lon"] == -76.6, str(p))
    p = satcom.parse_iridium_line("MSG: p-1713996046-e000 000001278.7213 1626270080 95% -68.40|-117.34|18.59 120 DL "
                                  "8:0:01 len:13/T1/F00 ric:3525766 fmt:05 seq:30 1000100011 0/0 csum:0b msg:ab9e. TXT: HELLO FROM ORBIT")
    check("Iridium pager message", p and p["ric"] == 3525766 and p["text"] == "HELLO FROM ORBIT", str(p))

    m = satcom.summarize_satdump({"pkt_name": "EGC", "timestamp": 1797500000.5, "sat_name": "AOR-W", "les_name": "Burum",
                                  "priority": "Safety", "message": "NAVAREA IV 1234/26. CHESAPEAKE BAY. BUOY OFF STATION."}, "STDC", 1537.7e6)
    check("SatDump STD-C message summary", m and m["src"] == "stdc" and m["sat"] == "AOR-W" and "NAVAREA" in m["text"]
          and m["priority"] == "Safety", str(m))
    m = satcom.summarize_satdump({"msg_name": "ACARS", "timestamp": 1797500001.0,
                                  "acars": {"reg": ".N123AB", "flight": "AA1234", "label": "H1", "msg_text": "POS N38.12 W076.45"}},
                                 "AERO6", 1545.1e6)
    check("SatDump Aero ACARS summary", m and m["src"] == "aero" and m["reg"] == "N123AB" and m["flight"] == "AA1234", str(m))
    check("empty SatDump packets are ignored", satcom.summarize_satdump({"timestamp": 1.0}, "STDC") is None)


def test_monitors(tmp):
    cfg = Config(os.path.join(tmp, "config.json"))
    cfg.data["recordings_dir"] = os.path.join(tmp, "rec")
    e = Engine(cfg, lambda *a: None)
    e.start({"kind": "demo", "center": 146.7e6})
    try:
        for kind in ("STDC", "AERO", "IRIDIUM"):
            try:
                e.monitors.start(kind)
                ok, msg = False, "started"
            except RuntimeError as ex:
                ok, msg = True, str(ex)
            check(f"{kind} refused with a reason on a radio that can't reach L-band", ok, msg[:100])
        check("the radio was left alone", abs(e.source.center - 146.7e6) < 1)
    finally:
        e.stop()


class FakeVFO:
    freq = 1537.7e6
    fsd = 24000.0


def test_satdump(tmp):
    t = satcom.tools()
    if not t["satdump"]:
        skip("SatDump pipelines with UDP output", "satdump not installed")
        skip("SatDump live on the network source", "satdump not installed")
        return
    d = satcom._pipelines_json(None, 12345)
    sinks = [x.get("udp_sinks") for x in satcom.parser_params(d)]
    check("SatDump pipelines with UDP output", "inmarsat_std_c" in d and "inmarsat_aero_6" in d and sinks
          and all(x and x["signalsearch"]["port"] == 12345 for x in sinks), f"{len(sinks)} parsers")
    for mode in ("STDC", "AERO6"):
        msgs = []
        dec = satcom.SatDumpDecoder(FakeVFO(), mode, t["satdump"], msgs.append)
        dec.ready.wait(60)                 # SatDump loads plugins (and may fetch TLEs) first
        rng = np.random.default_rng(0)
        n = np.arange(2400)
        for k in range(300):          # a BPSK carrier at the mode's symbol rate, in noise, until SatDump reports (every 10 s)
            sps = int(FakeVFO.fsd / satcom.INMARSAT[mode][1])
            sym = np.repeat(rng.choice([-1, 1], 2400 // sps + 1), sps)[:2400]
            iq = (sym * np.exp(2j * np.pi * 300 * (n + k * 2400) / FakeVFO.fsd) * 0.3
                  + (rng.standard_normal(2400) + 1j * rng.standard_normal(2400)) * 0.05).astype(np.complex64)
            dec.feed_iq(iq)
            time.sleep(0.1)
            if k > 120 and (dec.info.get("snr", 0) > 5 or dec.info.get("bad_frames", 0) > 0):
                break
        time.sleep(1.0)
        alive = dec.proc.poll() is None
        errs = list(dec.errors)
        dec.stop()
        check(f"SatDump live ({mode}) demodulates the receiver's IQ sent over UDP", alive and not errs
              and (dec.info.get("snr", 0) > 5 or dec.info.get("bad_frames", 0) > 0),
              " | ".join(errs[-2:]) or f"SNR {dec.info.get('snr')} dB, frames checked {dec.info.get('bad_frames', 0)}")


def test_iridium(tmp):
    t = satcom.tools()
    if not (t["iridium_extractor"] and t["iridium_toolkit"]):
        skip("Iridium burst found by gr-iridium from stdin", "gr-iridium / iridium-toolkit not installed")
        return
    cand = glob.glob(os.path.expanduser("~/.cache/signal-search-build/gr-iridium/test-data/prbs15-2M-20dB.sigmf-data")) + \
        glob.glob("/tmp/ref/gr-iridium/test-data/prbs15-2M-20dB.sigmf-data")
    msgs, sats = [], []
    d = satcom.IridiumDecoder(t["iridium_extractor"], t["iridium_toolkit"], 1622e6, 2e6, msgs.append, sats.append)
    d.ready.wait(90)                       # let GNU Radio start before samples arrive (it drops them otherwise)
    time.sleep(2)
    if cand:
        x = np.fromfile(cand[0], np.complex64)
    else:
        x = ((np.random.default_rng(1).standard_normal(2_000_000) + 1j) * 0.01).astype(np.complex64)
    for i in range(0, len(x), 131072):
        d.feed(x[i:i + 131072])
        time.sleep(0.06)
    deadline = time.time() + 40
    while time.time() < deadline and not d.info.get("bursts"):
        time.sleep(0.5)
    alive = d.ext.poll() is None and d.par.poll() is None and d.acars.poll() is None
    info = dict(d.info)
    d.stop()
    check("gr-iridium, iridium-parser.py and the ACARS reassembler run on stdin", alive, str(d.errors[-2:]))
    if cand:
        check("Iridium burst found by gr-iridium from stdin", info.get("bursts", 0) >= 1, str(info))
    else:
        print("[SKIP] gr-iridium's test burst not found (only checked it runs)")


if __name__ == "__main__":
    tmp = tempfile.mkdtemp()
    try:
        test_parsers()
        test_monitors(tmp)
        test_satdump(tmp)
        test_iridium(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{sum(results)}/{len(results)} checks passed")
    sys.exit(0 if all(results) else 1)
