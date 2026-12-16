"""Hamlib/GQRX-style remote control on TCP (default 4532), so logging programs,
Gpredict (Doppler) or `rigctl -m 2` can read and set the first receiver."""
from __future__ import annotations

import asyncio
import logging

log = logging.getLogger("rigctl")

HAMLIB_MODES = {"AM": "AM", "SAM": "AMS", "USB": "USB", "LSB": "LSB", "CW": "CW", "NFM": "FM", "WFM": "WFM",
                "DMR": "FM", "P25": "FM", "YSF": "FM", "NXDN": "FM", "NXDN96": "FM", "DSTAR": "FM",
                "DIGAUTO": "FM", "FREEDV": "USB"}
FROM_HAMLIB = {"AM": "AM", "AMS": "SAM", "USB": "USB", "LSB": "LSB", "CW": "CW", "CWR": "CW", "FM": "NFM",
               "WFM": "WFM", "PKTUSB": "USB", "PKTLSB": "LSB", "PKTFM": "NFM"}


class RigCtl:
    def __init__(self, server, port):
        self.server = server
        self.port = port
        self.srv = None

    async def start(self):
        self.srv = await asyncio.start_server(self._client, "0.0.0.0", self.port)
        log.info("rigctl listening on %d", self.port)

    def _vfo(self):
        eng = self.server.engine
        if not eng.vfos:
            return None
        return eng.vfos[min(eng.vfos)]

    async def _client(self, r, w):
        try:
            while True:
                line = await r.readline()
                if not line:
                    break
                cmd = line.decode(errors="replace").strip()
                w.write((self.handle(cmd) or "").encode())
                await w.drain()
                if cmd in ("q", "Q"):
                    break
        except Exception:
            pass
        finally:
            w.close()

    def handle(self, cmd: str) -> str:
        parts = cmd.split()
        if not parts:
            return ""
        c = parts[0].lstrip("+").lstrip("\\")
        v = self._vfo()
        eng = self.server.engine
        if c in ("f", "get_freq"):
            return f"{int(v.freq) if v else int(eng.source.center)}\n"
        if c in ("F", "set_freq") and len(parts) > 1:
            f = float(parts[1])
            if v:
                self.server.call_soon(lambda: self.server.set_vfo(v.id, dict(freq=f)))
            return "RPRT 0\n"
        if c in ("m", "get_mode"):
            if not v:
                return "FM\n15000\n"
            return f"{HAMLIB_MODES.get(v.mode, 'FM')}\n{int(v.hi - v.lo)}\n"
        if c in ("M", "set_mode") and len(parts) > 1:
            mode = FROM_HAMLIB.get(parts[1].upper())
            if v and mode:
                self.server.call_soon(lambda: self.server.set_vfo(v.id, dict(mode=mode)))
            return "RPRT 0\n"
        if c in ("l", "get_level") and len(parts) > 1 and parts[1].upper() == "STRENGTH":
            return f"{int(round((v.level_db if v else -150) - (v.noise_db if v else -150) - 54))}\n"
        if c in ("t", "get_ptt"):
            return "0\n"
        if c in ("v", "get_vfo"):
            return "VFOA\n"
        if c in ("V", "set_vfo", "T", "set_ptt", "L", "set_level", "U", "set_func"):
            return "RPRT 0\n"
        if c in ("chk_vfo",):
            return "0\n"
        if c in ("dump_state",):
            return ("0\n2\n2\n150000.000000 1500000000.000000 0x1ff -1 -1 0x10000003 0x3\n0 0 0 0 0 0 0\n"
                    "0 0 0 0 0 0 0\n0x1ff 1\n0x1ff 0\n0 0\n0x1e 2400\n0x2 500\n0x1 8000\n0x1 2400\n"
                    "0x20 15000\n0x20 8000\n0x40 230000\n0 0\n0\n0\n0\n0\n0\n0\n0\n0\n0x0\n0x0\n0x0\n0x0\n0x0\n0x0\n0\n")
        if c in ("q", "Q"):
            return ""
        return "RPRT -11\n"
