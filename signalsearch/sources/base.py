from __future__ import annotations

import numpy as np


class Source:
    """Interface every SDR source implements. read() is called from a dedicated thread."""
    kind = "base"
    label = "Source"
    rates: list[float] = []

    def __init__(self):
        self.center = 100e6
        self.rate = 2.048e6
        self.ppm = 0.0
        self.gain_mode_auto = True
        self.gains: dict[str, float] = {}

    # lifecycle
    def open(self): ...
    def close(self): ...
    def read(self, n: int) -> np.ndarray: raise NotImplementedError

    # control
    def set_center(self, f: float): self.center = float(f)
    def set_rate(self, r: float): self.rate = float(r)
    def set_gain(self, name: str, value: float): self.gains[name] = float(value)
    def set_agc(self, on: bool): self.gain_mode_auto = bool(on)
    def set_setting(self, key: str, value): ...
    def set_ppm(self, ppm: float): self.ppm = float(ppm)

    def describe(self) -> dict:
        """Capabilities for the UI: gain stages and ranges, rates, settings."""
        return dict(kind=self.kind, label=self.label, center=self.center, rate=self.rate,
                    rates=self.rates, gains=[], agc=self.gain_mode_auto, settings=[],
                    freq_range=[0, 6e9], ppm=self.ppm)
