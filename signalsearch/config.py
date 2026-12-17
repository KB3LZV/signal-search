"""Settings stored in ~/.config/signal-search/config.json (mode 600).
Secrets (API keys, passwords) are write-only through the web API."""
from __future__ import annotations

import copy
import json
import os
import sys
import threading

IS_WINDOWS = sys.platform.startswith("win")


def default_config_path():
    if IS_WINDOWS:
        return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "SignalSearch", "config.json")
    return "~/.config/signal-search/config.json"

SECRET_KEYS = {"repeaterbook_token", "rr_password", "rr_appkey"}

DEFAULTS = {
    "http": {"host": "0.0.0.0", "port": 8073},
    "source": {"kind": "demo", "args": "", "rate": 2048000, "center": 146700000},
    "max_vfos": 8,
    "fps": 20,
    "location": {"lat": None, "lon": None, "source": "none", "label": ""},
    "gpsd": {"enabled": False, "host": "127.0.0.1", "port": 2947},
    "keys": {"repeaterbook_token": "", "rb_contact_email": "", "rr_username": "",
             "rr_password": "", "rr_appkey": ""},
    "finder": {"radius_km": 60},
    "decoders": {"dsd_path": "", "freedv_path": "", "direwolf_path": "", "jt9_path": "",
                 "wsprd_path": "", "js8_path": "", "per_call_recordings": False},
    "rigctl": {"enabled": True, "port": 4532},
    "recordings_dir": "~/Documents/Signal Search/recordings" if IS_WINDOWS else "~/signal-search/recordings",
    "s_meter_offset": 0.0,
    "station": {"callsign": "", "grid": ""},
    "aprs": {"is_enabled": False, "radius_km": 150},
}


def _merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


class Config:
    def __init__(self, path: str | None = None):
        self.path = os.path.expanduser(path or os.environ.get("SIGNAL_SEARCH_CONFIG", default_config_path()))
        self.lock = threading.Lock()
        self.data = copy.deepcopy(DEFAULTS)
        if os.path.exists(self.path):
            try:
                with open(self.path) as f:
                    _merge(self.data, json.load(f))
            except Exception as e:  # keep running with defaults
                print(f"config: could not read {self.path}: {e}")

    def get(self, key, default=None):
        return self.data.get(key, default)

    def __getitem__(self, k):
        return self.data[k]

    def update(self, patch: dict):
        with self.lock:
            # empty secret fields in a patch mean "leave unchanged"
            keys = patch.get("keys")
            if isinstance(keys, dict):
                for k in list(keys):
                    if k in SECRET_KEYS and keys[k] in ("", None, "********"):
                        del keys[k]
            _merge(self.data, patch)
            self.save()

    def save(self):
        d = os.path.dirname(self.path)
        os.makedirs(d, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self.path)

    def public(self) -> dict:
        d = copy.deepcopy(self.data)
        for k in SECRET_KEYS:
            d["keys"][k] = "********" if self.data["keys"].get(k) else ""
        return d

    @property
    def recordings_dir(self):
        p = os.path.expanduser(self.data["recordings_dir"])
        os.makedirs(p, exist_ok=True)
        return p

    @property
    def data_dir(self):
        p = os.path.join(os.path.dirname(self.path), "data")
        os.makedirs(p, exist_ok=True)
        return p
