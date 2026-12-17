"""SoapySDR source: SDRplay RSP family (SoapySDRPlay3), RTL-SDR, Airspy, Airspy HF+,
HackRF, and network radios through SoapyRemote."""
from __future__ import annotations

import logging

import numpy as np

from .base import Source

log = logging.getLogger("soapy")

try:
    import SoapySDR  # type: ignore
    from SoapySDR import SOAPY_SDR_CF32, SOAPY_SDR_RX  # type: ignore
except Exception:  # pragma: no cover - optional at import time
    SoapySDR = None


def available() -> bool:
    return SoapySDR is not None


# Radio drivers to look for. Searching driver by driver skips Soapy's "audio" module
# (which probes every sound card and floods the log with ALSA/JACK errors) and the
# network discovery done by SoapyRemote.
RADIO_DRIVERS = ["rtlsdr", "sdrplay", "airspy", "airspyhf", "hackrf", "bladerf", "lime",
                 "plutosdr", "uhd", "rfspace", "netsdr", "miri", "redpitaya"]


def loaded_modules() -> list[str]:
    """Names of the Soapy modules installed on this machine, e.g. ['rtlsdr', 'sdrplay']."""
    if SoapySDR is None:
        return []
    import os
    names = set()
    try:
        for path in SoapySDR.listModules():
            base = os.path.basename(path).lower()
            for prefix in ("lib", ""):
                if base.startswith(prefix):
                    base = base[len(prefix):]
            base = base.split(".")[0].replace("support", "")
            names.add(base)
    except Exception:
        pass
    return sorted(names)


def enumerate_devices() -> list[dict]:
    if SoapySDR is None:
        return []
    out, seen = [], set()
    found = []
    for drv in RADIO_DRIVERS:
        try:
            found += list(SoapySDR.Device.enumerate({"driver": drv}))
        except Exception as e:
            log.debug("enumerate %s: %s", drv, e)
    for d in found:
        kw = {k: d[k] for k in d.keys()}
        key = tuple(sorted(kw.items()))
        if key in seen:
            continue
        seen.add(key)
        label = kw.get("label") or kw.get("product") or kw.get("driver", "device")
        args = ",".join(f"{k}={v}" for k, v in kw.items() if k in ("driver", "serial", "label", "remote", "remote:driver"))
        out.append(dict(kind="soapy", label=label, driver=kw.get("driver"), args=args or f"driver={kw.get('driver')}"))
    return out


# sensible default sample rates per driver (the Pi 5 is happy up to ~3 MSPS with several VFOs)
DEFAULT_RATES = {"rtlsdr": 2.048e6, "sdrplay": 2e6, "airspy": 3e6, "airspyhf": 768e3,
                 "hackrf": 4e6, "remote": 2.048e6}


class SoapySource(Source):
    kind = "soapy"

    def __init__(self, args: str = "", rate: float | None = None, center: float = 146.52e6,
                 antenna: str | None = None):
        super().__init__()
        if SoapySDR is None:
            raise RuntimeError("SoapySDR Python bindings are not installed (apt install python3-soapysdr)")
        self.args = args
        self.dev = SoapySDR.Device(args)
        self.driver = self.dev.getDriverKey().lower()
        self.label = self.dev.getHardwareKey() or self.driver
        rates = self.dev.listSampleRates(SOAPY_SDR_RX, 0)
        self.rates = sorted({float(r) for r in rates})[:40]
        if not self.rates:
            rr = self.dev.getSampleRateRange(SOAPY_SDR_RX, 0)
            self.rates = [r.minimum() for r in rr][:10]
        self.rate = float(rate or DEFAULT_RATES.get(self.driver, 2.048e6))
        if self.rates and self.rate not in self.rates and "rtlsdr" not in self.driver:
            self.rate = min(self.rates, key=lambda r: abs(r - self.rate))
        self.center = center
        if antenna:
            self.dev.setAntenna(SOAPY_SDR_RX, 0, antenna)
        self.stream = None
        self.buf = None
        self.hf_auto = self._detect_hf_direct()
        self.direct_mode = None

    # RTL-SDRs with an R820T/R820T2/R860 tuner (NESDR SMArt v5, RTL-SDR v3 and similar) reach HF by
    # "direct sampling" the Q branch. Older SoapyRTLSDR builds (Debian 12's 0.3.3) don't switch it
    # for you and report a 24 MHz floor, so Signal Search does it: below 24 MHz the radio is put in
    # Q-branch direct sampling, above it back to the tuner.
    HF_SWITCH = 24.0e6

    def _detect_hf_direct(self):
        if "rtlsdr" not in self.driver:
            return False
        try:
            info = " ".join(f"{k}={v}" for k, v in dict(self.dev.getHardwareInfo()).items())
        except Exception:
            info = ""
        if "blog v4" in f"{self.args} {self.label} {info}".lower():
            return False                        # the RTL-SDR Blog V4 has its own HF upconverter
        try:
            keys = {s.key for s in self.dev.getSettingInfo()}
            fr = self.dev.getFrequencyRange(SOAPY_SDR_RX, 0)
            lo, hi = fr[0].minimum(), fr[-1].maximum()
        except Exception:
            return False
        if "direct_samp" not in keys:
            return False
        if self.dev.readSetting("direct_samp") not in ("0", ""):
            return False                    # the user chose a direct-sampling mode themselves
        # R820T family: tuner from ~24 MHz to ~1.76 GHz (E4000 starts near 52 MHz and has no Q path)
        return lo <= 24.5e6 and 1.7e9 < hi < 1.8e9 or (lo < 1e6 and hi < 1.8e9)

    def _set_direct(self, f):
        if not self.hf_auto:
            return
        want = "2" if f < self.HF_SWITCH else "0"
        if want != self.direct_mode:
            try:
                self.dev.writeSetting("direct_samp", want)
                self.direct_mode = want
                log.info("RTL-SDR %s", "direct sampling (Q branch) for HF" if want == "2" else "tuner mode")
            except Exception as e:
                log.warning("could not switch direct sampling: %s", e)

    def open(self):
        d = self.dev
        d.setSampleRate(SOAPY_SDR_RX, 0, self.rate)
        try:
            d.setBandwidth(SOAPY_SDR_RX, 0, self.rate)
        except Exception:
            pass
        self.direct_mode = None
        self._set_direct(self.center)
        d.setFrequency(SOAPY_SDR_RX, 0, self.center)
        try:
            d.setGainMode(SOAPY_SDR_RX, 0, self.gain_mode_auto)
        except Exception:
            pass
        self.stream = d.setupStream(SOAPY_SDR_RX, SOAPY_SDR_CF32)
        d.activateStream(self.stream)
        log.info("opened %s at %.3f MSPS", self.label, self.rate / 1e6)

    def close(self):
        if self.stream is not None:
            try:
                self.dev.deactivateStream(self.stream)
                self.dev.closeStream(self.stream)
            except Exception:
                pass
            self.stream = None

    def read(self, n: int) -> np.ndarray:
        if self.buf is None or len(self.buf) != n:
            self.buf = np.empty(n, np.complex64)
        got = 0
        while got < n:
            sr = self.dev.readStream(self.stream, [self.buf[got:]], n - got, timeoutUs=500000)
            if sr.ret > 0:
                got += sr.ret
            elif sr.ret == -4:   # overflow: keep going
                continue
            elif sr.ret == -1:   # timeout
                if got:
                    break
                continue
            else:
                raise IOError(f"readStream error {sr.ret}")
        return self.buf[:got].copy()

    def set_center(self, f):
        super().set_center(f)
        self._set_direct(float(f))
        self.dev.setFrequency(SOAPY_SDR_RX, 0, float(f))

    def set_gain(self, name, value):
        super().set_gain(name, value)
        if name == "overall":
            self.dev.setGain(SOAPY_SDR_RX, 0, float(value))
        else:
            self.dev.setGain(SOAPY_SDR_RX, 0, name, float(value))

    def set_agc(self, on):
        super().set_agc(on)
        try:
            self.dev.setGainMode(SOAPY_SDR_RX, 0, bool(on))
        except Exception:
            pass

    def set_ppm(self, ppm):
        super().set_ppm(ppm)
        try:
            self.dev.setFrequencyCorrection(SOAPY_SDR_RX, 0, float(ppm))
        except Exception:
            pass

    def set_setting(self, key, value):
        if key == "antenna":
            self.dev.setAntenna(SOAPY_SDR_RX, 0, str(value))
        else:
            self.dev.writeSetting(key, str(value).lower() if isinstance(value, bool) else str(value))

    def describe(self):
        d = super().describe()
        dev = self.dev
        gains = []
        for g in dev.listGains(SOAPY_SDR_RX, 0):
            r = dev.getGainRange(SOAPY_SDR_RX, 0, g)
            gains.append(dict(name=g, min=r.minimum(), max=r.maximum(), step=r.step() or 1,
                              value=dev.getGain(SOAPY_SDR_RX, 0, g)))
        settings = []
        try:
            for s in dev.getSettingInfo():
                settings.append(dict(key=s.key, name=s.name, type=int(s.type), value=dev.readSetting(s.key),
                                     options=list(s.options), description=s.description))
        except Exception:
            pass
        ants = list(dev.listAntennas(SOAPY_SDR_RX, 0))
        if len(ants) > 1:
            settings.insert(0, dict(key="antenna", name="Antenna", type=4, options=ants,
                                    value=dev.getAntenna(SOAPY_SDR_RX, 0)))
        fr = dev.getFrequencyRange(SOAPY_SDR_RX, 0)
        rng = [fr[0].minimum(), fr[-1].maximum()] if fr else [0, 6e9]
        if self.hf_auto:
            rng = [100e3, max(rng[1], 1.7e9)]   # tuner range plus HF through direct sampling
        d.update(label=self.label, driver=self.driver, gains=gains, settings=settings, freq_range=rng,
                 hf_direct=self.hf_auto, direct_mode=self.direct_mode)
        return d
