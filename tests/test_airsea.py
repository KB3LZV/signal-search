"""Aircraft and ship tests: AIS, ACARS, ADS-B, VDL2, HFDL and the radio take-over ("monitors").

Always run (pure Python):
  * AIS: payload parser checked against known sentences; real GMSK bursts (the same framing
    AIS-catcher decodes) on both channels, through an AIS receiver -> ships with names and positions
  * ACARS: real MSK blocks (the same audio acarsdec decodes), AM-modulated on two channels, through
    one ACARS receiver -> both messages, position parsed from the text
  * Monitors: AIS/ACARS take over the demo radio and give it back; ADS-B is refused on a radio that
    can't reach 1090 MHz

Run when the tools are installed (install.sh builds them):
  * ADS-B: DF17 squitters (checked with pyModeS when available) -> raw IQ sink -> readsb -> aircraft
    with call sign, altitude, speed and position
  * VDL2 / HFDL: dumpvdl2 and dumphfdl take IQ on stdin and keep running; JSON summaries

    python3 tests/test_airsea.py
"""
import os
import shutil
import sys
import tempfile
import time
import wave

import numpy as np
from scipy import signal

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from signalsearch.config import Config  # noqa: E402
from signalsearch.datamodes import acars, adsb, airband, ais  # noqa: E402
from signalsearch.engine import Engine  # noqa: E402
from signalsearch.monitors import tools  # noqa: E402

results = []
REQUIRE = os.environ.get("REQUIRE_AIRSEA_TOOLS") == "1"
SENT = ["!AIVDM,1,1,,B,15M67FC000G?ufbE`FepT@3n00Sa,0*5C",
        "!AIVDM,1,1,,A,13aEOK?P00PD2wVMdLDRhgvL289?,0*26",
        "!AIVDM,1,1,,B,B6CdCm0t3`tba35f@V9faHi7kP06,0*58"]
TYPE5 = ["!AIVDM,2,1,1,A,55?MbV02;H;s<HtKR20EHE:0@T4@Dn2222222216L961O5Gf0NSQEp6ClRp8,0*1C",
         "!AIVDM,2,2,1,A,88888888880,2*25"]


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


def engine(tmp, emit, spec):
    cfg = Config(os.path.join(tmp, "config.json"))
    cfg.data["recordings_dir"] = os.path.join(tmp, "rec")
    e = Engine(cfg, emit)
    e.start(spec)
    return e


def close(e):
    e.monitors.stop(restore=False)
    e.stop()
    for x in list(e.vfos.values()):
        e.delete_vfo(x.id)


# ---------------------------------------------------------------- AIS
def test_ais(tmp):
    m = ais.parse(ais.nmea_payload_bits(SENT[0]))
    check("AIS position report fields", m["mmsi"] == 366053209 and abs(m["lat"] - 37.802118) < 1e-5
          and abs(m["lon"] + 122.341618) < 1e-5 and m["cog"] == 219.3, str(m))
    m = ais.parse(ais.nmea_payload_bits(TYPE5[0]) + ais.nmea_payload_bits(TYPE5[1]))
    check("AIS static data (type 5)", m["name"] == "EVER DIADEM" and m["callsign"] == "3FOF8"
          and m["destination"] == "NEW YORK" and m["length"] == 295, str({k: m.get(k) for k in ("name", "callsign", "destination", "length")}))
    check("AIS payload -> NMEA round trip", ais.to_nmea(ais.nmea_payload_bits(SENT[1]), "A") == SENT[1])

    fs, center = 288000.0, 162.0e6
    bursts = []
    for k, s in enumerate(SENT):
        b = signal.resample_poly(ais.encode(ais.nmea_payload_bits(s)), 6, 1)
        off = -25e3 if k % 2 == 0 else 25e3              # A and B channels
        bursts.append((b, off))
    five = ais.nmea_payload_bits(TYPE5[0]) + ais.nmea_payload_bits(TYPE5[1])
    bursts.append((signal.resample_poly(ais.encode(five), 6, 1), 25e3))
    parts = [np.zeros(int(fs * 0.5), np.complex64)]
    for b, off in bursts:
        n = np.arange(len(b))
        parts += [b * np.exp(2j * np.pi * (off + 800) * n / fs) * 0.3, np.zeros(int(fs * 0.15), np.complex64)]
    parts.append(np.zeros(int(fs * 0.6), np.complex64))
    iq = np.concatenate(parts)
    iq = iq + (np.random.default_rng(4).standard_normal(len(iq)) * 0.01).astype(np.complex64)
    path = os.path.join(tmp, f"ais_{int(center)}Hz_IQ.wav")
    write_iq(path, iq, fs)
    got = []
    e = engine(tmp, lambda k, p: got.append(p) if k == "ship" else None, {"kind": "file", "path": path})
    try:
        e.create_vfo(161.975e6, "AIS", channels=[161.975e6, 162.025e6])
        time.sleep(len(iq) / fs + 1.5)
        ships = dict(e.ships)
    finally:
        close(e)
    check("AIS bursts on both channels decoded through the receiver", {366053209, 244670316, 423302100, 351759000} <= set(ships),
          str(sorted(ships)))
    s = ships.get(351759000, {})
    check("AIS ship gets its name from the static message", s.get("name") == "EVER DIADEM", str(s.get("name")))
    s = ships.get(366053209, {})
    check("AIS ship has a map position", abs(s.get("lat", 0) - 37.802118) < 1e-4, str(s.get("lat")))


# ---------------------------------------------------------------- ACARS
def test_acars(tmp):
    fs, center = 500000.0, 131.6375e6
    a1 = acars.encode_audio(text="POSN38123W076456,TEST FROM KB3LZV", reg=".N123AB", flight="AA1234")
    a2 = acars.encode_audio(mode="2", reg=".N456CD", label="Q0", bid="5", flight="DL0042")
    iq = np.zeros(int(fs * 3.0), np.complex64)
    for au, f, t0 in ((a1, 131.55e6, 0.4), (a2, 131.725e6, 1.4)):
        up = signal.resample_poly(au, 40, 1)                 # 12.5 kHz -> 500 kHz
        n = np.arange(len(up))
        burst = (1 + 0.7 * up) * np.exp(2j * np.pi * (f - center + 600) * n / fs) * 0.25
        i0 = int(t0 * fs)
        iq[i0:i0 + len(burst)] += burst.astype(np.complex64)
    iq += ((np.random.default_rng(2).standard_normal(len(iq)) + 1j * np.random.default_rng(3).standard_normal(len(iq))) * 0.01).astype(np.complex64)
    path = os.path.join(tmp, f"acars_{int(center)}Hz_IQ.wav")
    write_iq(path, iq, fs)
    got = []
    e = engine(tmp, lambda k, p: got.append(p) if k == "airmsg" else None, {"kind": "file", "path": path})
    try:
        e.create_vfo(131.55e6, "ACARS", channels=[131.55e6, 131.725e6])
        time.sleep(len(iq) / fs + 1.5)
        pos = dict(e.air_pos)
    finally:
        close(e)
    regs = {m.get("reg") for m in got}
    check("ACARS blocks on two channels decoded through one receiver", {"N123AB", "N456CD"} <= regs, str(regs))
    m = next((m for m in got if m.get("reg") == "N123AB"), {})
    check("ACARS fields (flight, label, text)", m.get("flight") == "AA1234" and m.get("label") == "H1"
          and "KB3LZV" in m.get("text", ""), str({k: m.get(k) for k in ("flight", "label", "text")}))
    check("ACARS position from the message text goes on the map", any(abs(p["lat"] - 38.205) < 0.01 for p in pos.values()), str(list(pos.values())[:1]))


# ---------------------------------------------------------------- monitors on the demo radio
def test_monitors(tmp):
    events = []
    e = engine(tmp, lambda k, p: events.append(p) if k == "monitor" else None, {"kind": "demo", "center": 146.7e6})
    try:
        c0 = e.source.center
        st = e.monitors.start("AIS")
        check("AIS monitor takes over the radio", st["active"] == "AIS" and abs(e.source.center - 162.25e6) < 1e3
              and any(v.mode == "AIS" for v in e.vfos.values()), f"centre {e.source.center / 1e6:.3f}")
        st = e.monitors.start("ACARS")
        v = next((v for v in e.vfos.values() if v.mode == "ACARS"), None)
        check("ACARS monitor covers several channels", v is not None and len(st["channels"]) >= 3, str(st["channels"]))
        check("switching monitors removes the previous receiver", not any(v.mode == "AIS" for v in e.vfos.values()))
        e.monitors.stop()
        check("stopping gives the radio back", abs(e.source.center - c0) < 1e3 and not e.vfos, f"{e.source.center / 1e6:.3f}")
        try:
            e.monitors.start("ADSB")
            ok, msg = tools(e.cfg.data)["readsb"] is None, "started"
        except RuntimeError as ex:
            ok, msg = True, str(ex)
        check("ADS-B refused with a clear reason when it can't run here", ok, msg[:90])
        check("monitor changes are announced", len(events) >= 3)
    finally:
        close(e)


# ---------------------------------------------------------------- ADS-B
def test_adsb(tmp):
    icao = 0xA1B2C3
    msgs = []
    for k in range(12):
        lat, lon = 38.98 + k * 0.002, -76.55 + k * 0.003
        msgs += [adsb.ident(icao, "SWA1234"), adsb.position(icao, lat, lon, 24000, False),
                 adsb.position(icao, lat + 1e-4, lon + 1e-4, 24000, True), adsb.velocity(icao, 420, 75, -1024)]
    try:
        import pyModeS as pms
        d = pms.decode(msgs[0])
        check("DF17 test messages are valid (pyModeS)", d.get("crc_valid") and d.get("callsign") == "SWA1234", str(d))
    except ImportError:
        print("[SKIP] pyModeS not installed")
    exe = tools({})["readsb"]
    if not exe:
        skip("ADS-B through readsb", "readsb not installed")
        return
    fs = adsb.RATE
    iq = adsb.modulate(msgs, gap_s=0.03)
    iq = (iq + (np.random.default_rng(1).standard_normal(len(iq)) * 0.01).astype(np.complex64))
    path = os.path.join(tmp, "adsb_1090000000Hz_IQ.wav")
    write_iq(path, np.concatenate([np.zeros(int(fs * 0.2), np.complex64), iq]), fs)
    got = []
    e = engine(tmp, lambda k, p: got.append(p) if k == "aircraft" else None, {"kind": "file", "path": path})
    try:
        dec = adsb.ReadsbDecoder(exe, e.on_aircraft, 39.0, -76.6)
        e.raw_sinks.append(dec)
        time.sleep(len(iq) / fs + 4)
        dec.stop()
    finally:
        close(e)
    ac = {a["hex"]: a for p in got for a in p["aircraft"]}.get("a1b2c3", {})
    check("ADS-B aircraft decoded by readsb from the radio's raw IQ", ac.get("flight") == "SWA1234"
          and ac.get("alt") == 24000 and abs((ac.get("gs") or 0) - 420) < 2, str({k: ac.get(k) for k in ("flight", "alt", "gs", "track")}))
    check("ADS-B aircraft has a position", abs(ac.get("lat", 0) - 38.98) < 0.03 and abs(ac.get("lon", 0) + 76.55) < 0.04,
          str((ac.get("lat"), ac.get("lon"))))


# ---------------------------------------------------------------- VDL2 / HFDL
def test_vdl2_hfdl(tmp):
    m = airband.summarize({"vdl2": {"freq": 136975000, "sig_level": -20.1, "avlc": {
        "src": {"addr": "A1B2C3", "type": "Aircraft", "status": "Airborne"}, "dst": {"addr": "10916D", "type": "Ground station"},
        "acars": {"reg": ".N123AB", "flight": "AA1234", "label": "H1", "msg_text": "HELLO", "blk_id": "1", "mode": "2"},
        "xid": {"vdl_params": [{"name": "ac_location", "value": {"loc": {"lat": 39.1, "lon": -76.7}, "alt": 31000}}]}}}})
    check("VDL2 JSON summary", m["hex"] == "a1b2c3" and m["reg"] == "N123AB" and m["lat"] == 39.1 and m["alt"] == 31000, str(m))
    m = airband.summarize({"hfdl": {"freq": 8927000, "lpdu": {"src": {"type": "Aircraft", "id": 21, "ac_info": {"icao": "ABCDEF"}},
                                                              "hfnpdu": {"flight_id": "UAL123", "pos": {"lat": 45.5, "lon": -30.25}}}}})
    check("HFDL JSON summary", m["hex"] == "abcdef" and m["flight"] == "UAL123" and m["lon"] == -30.25, str(m))
    t = tools({})
    for name, kind in (("dumpvdl2", "VDL2"), ("dumphfdl", "HFDL")):
        if not t[name]:
            skip(f"{name} runs on IQ from stdin", f"{name} not installed")
            continue
        if kind == "VDL2":
            c, ch = airband.vdl2_plan(2.1e6)
            d = airband.vdl2(t[name], c, ch, 2.1e6, lambda m: None)
        else:
            c, ch = airband.hfdl_plan("8.9 MHz", 2e6)
            d = airband.hfdl(t[name], c, ch, 2e6, lambda m: None)
        rng = np.random.default_rng(0)
        for _ in range(30):
            d.feed(((rng.standard_normal(65536) + 1j * rng.standard_normal(65536)) * 0.01).astype(np.complex64))
            time.sleep(0.02)
        time.sleep(1.0)
        ok = d.running and d.proc.poll() is None
        d.stop()
        check(f"{name} runs on IQ from stdin", ok, " | ".join(d.errors[-2:]))


if __name__ == "__main__":
    tmp = tempfile.mkdtemp()
    try:
        test_ais(tmp)
        test_acars(tmp)
        test_monitors(tmp)
        test_adsb(tmp)
        test_vdl2_hfdl(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{sum(results)}/{len(results)} checks passed")
    sys.exit(0 if all(results) else 1)
