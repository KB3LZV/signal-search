"""DSP self-tests: python3 -m pytest tests (or python3 tests/test_dsp.py)"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signalsearch.dsp.audio import CTCSSDetector  # noqa: E402
from signalsearch.dsp.channelizer import Channelizer, ChannelTap, pick_decimation  # noqa: E402
from signalsearch.dsp.filters import Rational  # noqa: E402
from signalsearch.finder.extras import eibi_season  # noqa: E402
from signalsearch.finder.geo import distance_km, from_grid, to_grid  # noqa: E402


def run_tap(fs, off, fsig, min_rate, half_bw, block=50000, secs=0.4):
    ch = Channelizer(fs)
    tap = ChannelTap(ch, off, pick_decimation(ch, min_rate), half_bw)
    n = np.arange(int(fs * secs))
    x = (0.5 * np.exp(2j * np.pi * fsig * n / fs)).astype(np.complex64)
    out = []
    for i in range(0, len(x), block):
        X, b0 = ch.process(x[i:i + block])
        if X is not None:
            out.append(tap.process(X, b0))
    return np.concatenate(out)[2000:], tap.fs_out


def test_channelizer_frequency_and_continuity():
    for off, fsig in [(120000.0, 123456.7), (-300000.3, -297000.0), (500.0, 1500.0)]:
        y, fo = run_tap(2.048e6, off, fsig, 8000, 4000)
        inst = np.angle(y[1:] * np.conj(y[:-1])) * fo / (2 * np.pi)
        assert abs(inst.mean() - (fsig - off)) < 0.5
        ph = np.unwrap(np.angle(y))
        t = np.arange(len(y))
        resid = ph - np.polyval(np.polyfit(t, ph, 1), t)
        assert np.abs(resid).max() < 0.02          # no phase jumps between FFT blocks


def test_rational_resampler_streaming_matches_tone():
    rs = Rational.for_rates(31250, 12000)
    fs = 31250
    x = np.sin(2 * np.pi * 1000 * np.arange(fs) / fs).astype(np.float32)
    y = np.concatenate([rs.process(x[i:i + 777]) for i in range(0, len(x), 777)])[200:]
    f = np.fft.rfftfreq(len(y), 1 / 12000)[np.argmax(np.abs(np.fft.rfft(y * np.hanning(len(y)))))]
    assert abs(f - 1000) < 2


def test_ctcss_detect():
    fs = 12000
    d = CTCSSDetector(fs)
    t = np.arange(fs * 3) / fs
    x = (0.1 * np.sin(2 * np.pi * 107.2 * t) + 0.5 * np.random.default_rng(1).standard_normal(len(t)) * 0.05).astype(np.float32)
    tone = None
    for i in range(0, len(x), 600):
        tone = d.process(x[i:i + 600], True)
    assert tone == 107.2


def test_geo():
    lat, lon = from_grid("FM19la")
    assert to_grid(lat, lon) == "FM19la"
    assert abs(distance_km(39.0, -76.5, 39.0, -77.5) - 86.4) < 1.0


def test_eibi_season():
    import datetime as dt
    assert eibi_season(dt.date(2026, 12, 16)) == "b26"
    assert eibi_season(dt.date(2027, 2, 1)) == "b26"
    assert eibi_season(dt.date(2026, 6, 1)) == "a26"


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v()
            print("ok", k)
