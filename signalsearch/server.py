"""Web server: static UI, REST API, and one WebSocket per browser for spectrum,
audio and control."""
from __future__ import annotations

import asyncio
import collections
import json
import logging
import os
import struct
import time
import uuid

import aiohttp
import numpy as np
from aiohttp import web

from . import __version__, decoders, monitors
from .dsp.spectrum import view_frame
from .dsp.vfo import MODES
from .datamodes.aprs import AprsIs
from .engine import Engine
from .finder import Finder
from .finder.extras import GPSD, EiBi
from .finder.geo import from_grid, to_grid
from .rigctl import RigCtl

log = logging.getLogger("server")
WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web")
DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
DOCS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs")
SPEC_HDR = struct.Struct("<BBHdddI")
AUDIO_HDR = struct.Struct("<BBHI")


class _RangeList:
    """Lazy list of frequencies lo, lo+step, ... for search scanning."""

    def __init__(self, lo, step, n, mode):
        self.lo, self.step, self.n, self.mode = lo, step, n, mode

    def __len__(self):
        return self.n

    def __getitem__(self, i):
        return dict(freq=self.lo + (i % self.n) * self.step, mode=self.mode, name="search")


class Client:
    def __init__(self, ws, cid):
        self.ws = ws
        self.cid = cid
        self.view = None          # (start, stop, width)
        self.fps = 20
        self.last_frame = 0.0
        self.listen: set[int] = set()
        self.q = collections.deque()
        self.ev = asyncio.Event()
        self.alive = True

    def push(self, item, droppable=False):
        if droppable and len(self.q) > 30:
            return
        if len(self.q) > 400:
            self.q.clear()
        self.q.append(item)
        self.ev.set()

    async def sender(self):
        try:
            while self.alive:
                await self.ev.wait()
                self.ev.clear()
                while self.q:
                    item = self.q.popleft()
                    if isinstance(item, (bytes, bytearray)):
                        await self.ws.send_bytes(item)
                    else:
                        await self.ws.send_str(item)
        except Exception:
            pass
        finally:
            self.alive = False


class Server:
    def __init__(self, cfg):
        self.cfg = cfg
        self.loop = None
        self.clients: list[Client] = []
        self.engine = Engine(cfg, self._emit_threadsafe)
        self.finder = Finder(cfg)
        self.eibi = EiBi(cfg.data_dir)
        self.gpsd = None
        self.session = None
        self.seq = 0
        self.latest = None
        self.scans: dict[int, asyncio.Task] = {}
        self.sweep_task = None
        self.sweep_wait = None
        self.sweep_result = None
        self.pending_delete: dict[str, asyncio.TimerHandle] = {}
        self.bookmarks_path = os.path.join(cfg.data_dir, "bookmarks.json")
        self.aprs_is = AprsIs(self.engine._aprs_packet)
        self._aprs_key = None

    # ------------------------------------------------------------ plumbing
    def _emit_threadsafe(self, kind, payload):
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._on_emit, kind, payload)

    def call_soon(self, fn):
        self.loop.call_soon_threadsafe(fn)

    def broadcast(self, msg: dict, only=None):
        s = json.dumps(msg, default=float)
        for c in list(self.clients):
            if only is None or c.cid == only:
                c.push(s)

    def _on_emit(self, kind, payload):
        if kind == "spectrum":
            db, center, fs = payload
            self.latest = payload
            w = self.sweep_wait
            if w and abs(center - w["center"]) < 1:
                w["frames"].append(db)
                if len(w["frames"]) >= w["n"] and not w["fut"].done():
                    w["fut"].set_result(w["frames"])
            self.seq += 1
            now = time.time()
            for c in self.clients:
                if now - c.last_frame < 1.0 / max(1, c.fps) - 0.004:
                    continue
                c.last_frame = now
                start, stop, width = c.view or (center - fs / 2, center + fs / 2, 1024)
                a, b, v = view_frame(db, fs, center, start, stop, width)
                c.push(SPEC_HDR.pack(1, 0, len(v), a, b, center, self.seq) + v.tobytes(), droppable=True)
        elif kind == "audio":
            vid, rate, pcm = payload
            pkt = None
            for c in self.clients:
                if vid in c.listen:
                    pkt = pkt or AUDIO_HDR.pack(2, 0, vid, int(rate)) + pcm
                    c.push(pkt)
        elif kind == "center":
            self.broadcast(dict(t="center", **payload))
            self.broadcast_vfos()
        elif kind == "source":
            self.broadcast(dict(t="source", source=payload))
        elif kind == "decoder":
            self.broadcast(dict(t="decoder", **payload))
        elif kind == "event":
            self.broadcast(dict(t="event", **payload))
        elif kind in ("aprs", "wsjt", "text", "aircraft", "ship", "iridium"):
            self.broadcast(dict(t=kind, **payload))
        elif kind == "airmsg":
            self.broadcast(dict(t="airmsg", msg=payload))
        elif kind == "satmsg":
            self.broadcast(dict(t="satmsg", msg=payload))
        elif kind == "monitor":
            self.broadcast(dict(t="monitor", monitor=payload))

    def vfo_list(self):
        return [v.to_dict() for v in self.engine.vfos.values()]

    def broadcast_vfos(self):
        self.broadcast(dict(t="vfos", vfos=self.vfo_list()))

    async def _meters(self):
        n = 0
        while True:
            await asyncio.sleep(0.1)
            n += 1
            if not self.clients:
                continue
            msg = dict(t="meters", m=self.engine.meters(), load=round(self.engine.load, 3),
                       drops=self.engine.drops)
            if n % 10 == 0:
                msg["signals"] = self.engine.signals[:80]
                msg["activity"] = self.engine.finder.log[-60:]
                msg["iqrec"] = bool(self.engine.iq_rec)
            self.broadcast(msg)

    def state(self, client=None):
        s = self.engine.source
        loc = self.cfg["location"]
        return dict(t="init", version=__version__, source=self.engine.describe(),
                    center=s.center if s else 0, rate=s.rate if s else 0, vfos=self.vfo_list(),
                    modes=list(MODES), config=self.cfg.public(), location=loc,
                    grid=to_grid(loc["lat"], loc["lon"]) if loc.get("lat") is not None else "",
                    decoders=dict(decoders.status(self.cfg.data), **monitors.tools(self.cfg.data)),
                    finder=self.finder.status(), monitor=self.engine.monitors.state(),
                    cid=client.cid if client else None)

    # ------------------------------------------------------------ VFO ops
    def set_vfo(self, vid, patch):
        v = self.engine.update_vfo(vid, **patch)
        if v:
            self.broadcast(dict(t="vfo", vfo=v.to_dict()))

    # ------------------------------------------------------------ websocket
    async def ws_handler(self, request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20)
        await ws.prepare(request)
        client = Client(ws, str(uuid.uuid4()))
        sender = asyncio.ensure_future(client.sender())
        self.clients.append(client)
        try:
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                try:
                    m = json.loads(msg.data)
                    await self.on_ws(client, m)
                except Exception as e:
                    log.exception("ws message")
                    client.push(json.dumps(dict(t="event", level="error", text=str(e))))
        finally:
            client.alive = False
            client.ev.set()
            sender.cancel()
            if client in self.clients:
                self.clients.remove(client)
            self._schedule_cleanup(client.cid)
        return ws

    def _schedule_cleanup(self, cid):
        if any(c.cid == cid for c in self.clients):
            return

        def drop():
            self.pending_delete.pop(cid, None)
            if any(c.cid == cid for c in self.clients):
                return
            for v in list(self.engine.vfos.values()):
                if v.owner == cid:
                    self._stop_scan(v.id)
                    self.engine.delete_vfo(v.id)
            self.broadcast_vfos()

        self.pending_delete[cid] = self.loop.call_later(45, drop)

    async def on_ws(self, c: Client, m: dict):
        t = m.get("t")
        eng = self.engine
        if t == "hello":
            cid = str(m.get("cid") or c.cid)[:64]
            c.cid = cid
            h = self.pending_delete.pop(cid, None)
            if h:
                h.cancel()
            mine = [v for v in eng.vfos.values() if v.owner == cid]
            if not mine:
                src = eng.source
                if src and src.kind == "demo":
                    f = 146.94e6
                else:
                    f = round((src.center + src.rate * 0.1 if src else 146.52e6) / 12500) * 12500
                f = float(m.get("freq") or f)
                try:
                    mine = [eng.create_vfo(f, m.get("mode", "NFM"), owner=cid)]
                except RuntimeError as e:
                    c.push(json.dumps(dict(t="event", level="warn", text=str(e))))
            c.listen = {v.id for v in mine}
            c.push(json.dumps(self.state(c), default=float))
            self.broadcast_vfos()
        elif t == "view":
            c.view = (float(m["start"]), float(m["stop"]), int(m.get("width", 1024)))
            c.fps = int(min(max(int(m.get("fps", 20)), 2), 30))
        elif t == "vfo.new":
            v = eng.create_vfo(float(m["freq"]), m.get("mode", "NFM"), owner=c.cid)
            c.listen.add(v.id)
            self.broadcast_vfos()
            c.push(json.dumps(dict(t="vfo.created", id=v.id)))
        elif t == "vfo.set":
            patch = {k: m[k] for k in m if k not in ("t", "id")}
            self.set_vfo(int(m["id"]), patch)
        elif t == "vfo.del":
            self._stop_scan(int(m["id"]))
            eng.delete_vfo(int(m["id"]))
            c.listen.discard(int(m["id"]))
            self.broadcast_vfos()
        elif t == "listen":
            (c.listen.add if m.get("on", True) else c.listen.discard)(int(m["id"]))
        elif t == "center":
            eng.set_center(float(m["freq"]))
        elif t == "device":
            patch = {k: m[k] for k in m if k != "t"}
            await self.loop.run_in_executor(None, eng.device, patch)
        elif t == "rec":
            (eng.start_recording if m.get("on") else eng.stop_recording)(int(m["id"]))
            self.broadcast_vfos()
        elif t == "iqrec":
            eng.start_iq_recording() if m.get("on") else eng.stop_iq_recording()
            self.broadcast(dict(t="source", source=eng.describe()))
        elif t == "scan.start":
            self._start_scan(int(m["id"]), m.get("list") or [], float(m.get("dwell", 0.15)),
                             float(m.get("hold", 3.0)))
        elif t == "scan.stop":
            self._stop_scan(int(m["id"]))
        elif t == "search.start":
            lo, hi = sorted((float(m["lo"]), float(m["hi"])))
            step = max(10.0, float(m.get("step", 5000)))
            if (hi - lo) / step > 200000:
                raise ValueError("search range has too many steps; use a bigger step")
            self._start_scan(int(m["id"]), dict(lo=lo, hi=hi, step=step, mode=m.get("mode")),
                             float(m.get("dwell", 0.1)), float(m.get("hold", 3.0)))
        elif t == "sweep.start":
            if self.sweep_task and not self.sweep_task.done():
                self.sweep_task.cancel()
            self.sweep_task = asyncio.ensure_future(self._sweep(float(m["lo"]), float(m["hi"]), m.get("name", "")))
        elif t == "sweep.stop":
            if self.sweep_task:
                self.sweep_task.cancel()

    # ------------------------------------------------------------ scanner
    def _start_scan(self, vid, items, dwell, hold):
        self._stop_scan(vid)
        if isinstance(items, dict):     # search a range: lo..hi in steps
            r = items
            n = int((r["hi"] - r["lo"]) // r["step"]) + 1
            items = _RangeList(r["lo"], r["step"], n, r.get("mode"))
        else:
            items = [i for i in items if i.get("freq")]
        if not items:
            return
        self.scans[vid] = asyncio.ensure_future(self._scan(vid, items, dwell, hold))

    def _stop_scan(self, vid):
        t = self.scans.pop(vid, None)
        if t:
            t.cancel()
            self.broadcast(dict(t="scan", id=vid, state="stopped"))

    async def _scan(self, vid, items, dwell, hold):
        eng = self.engine
        v = eng.vfos.get(vid)
        if not v:
            return
        if v.squelch <= -149 and not v.squelch_auto:
            self.set_vfo(vid, dict(squelch_auto=True))
        i = 0
        try:
            while vid in eng.vfos:
                it = items[i % len(items)]
                before = eng.source.center
                patch = dict(freq=float(it["freq"]))
                if it.get("mode") in MODES:
                    patch["mode"] = it["mode"]
                self.set_vfo(vid, patch)
                settle = 0.35 if eng.source.center != before else 0.12
                await asyncio.sleep(settle + dwell)
                if v.sq_open:
                    self.broadcast(dict(t="scan", id=vid, state="hold", item=it))
                    quiet = 0.0
                    while quiet < hold:
                        await asyncio.sleep(0.2)
                        quiet = 0.0 if v.sq_open else quiet + 0.2
                    self.broadcast(dict(t="scan", id=vid, state="scan"))
                i += 1
        except asyncio.CancelledError:
            pass

    # ------------------------------------------------------------ band sweep
    async def _sweep(self, lo, hi, name=""):
        """Step the SDR across lo..hi and stitch the middle of each capture into one panorama."""
        eng = self.engine
        src = eng.source
        if not src or src.kind in ("file",):
            self.broadcast(dict(t="sweep", state="error", text="This source cannot be retuned"))
            return
        fr = src.describe().get("freq_range", [0, 6e9])
        lo, hi = max(lo, fr[0]), min(hi, fr[1])
        if hi <= lo:
            self.broadcast(dict(t="sweep", state="error", text="That range is outside what this radio covers"))
            return
        home = src.center
        use = src.rate * 0.8                     # skip the filter roll-off at the edges
        steps = max(1, int(-(-(hi - lo) // use)))
        if steps > 400:
            self.broadcast(dict(t="sweep", state="error", text="Range too wide for one sweep (max ~400 steps)"))
            return
        pano_n = 4096
        pano = [None] * pano_n
        sigs = []
        try:
            for i in range(steps):
                c = lo + use * (i + 0.5)
                await self.loop.run_in_executor(None, eng.set_center, c)
                c = eng.source.center
                fut = self.loop.create_future()
                await asyncio.sleep(0.25)
                self.sweep_wait = dict(center=c, frames=[], n=4, fut=fut)
                try:
                    frames = await asyncio.wait_for(fut, 5)
                except asyncio.TimeoutError:
                    continue
                finally:
                    self.sweep_wait = None
                db = np.mean(frames, axis=0)
                N = len(db)
                f_axis = c - src.rate / 2 + (np.arange(N) + 0.5) * src.rate / N
                keep = np.abs(f_axis - c) <= use / 2
                fa, da = f_axis[keep], db[keep]
                idx = ((fa - lo) / (hi - lo) * pano_n).astype(int)
                ok = (idx >= 0) & (idx < pano_n)
                for k, v in zip(idx[ok], da[ok]):
                    if pano[k] is None or v > pano[k]:
                        pano[k] = float(v)
                for sg in eng.finder.scan(db, src.rate, c):
                    if lo <= sg["freq"] <= hi and abs(sg["freq"] - c) <= use / 2:
                        sigs.append(sg)
                self.broadcast(dict(t="sweep", state="progress", step=i + 1, steps=steps, name=name))
            fill = min((v for v in pano if v is not None), default=-140.0)
            pano = [round(v if v is not None else fill, 1) for v in pano]
            sigs.sort(key=lambda d: -d["snr"])
            self.sweep_result = dict(lo=lo, hi=hi, name=name, db=pano, signals=sigs[:300], t=time.time())
            self.broadcast(dict(t="sweep", state="done", result=self.sweep_result))
        except asyncio.CancelledError:
            self.broadcast(dict(t="sweep", state="stopped"))
        finally:
            self.sweep_wait = None
            await self.loop.run_in_executor(None, eng.set_center, home)

    # ------------------------------------------------------------ REST
    async def api_state(self, request):
        return web.json_response(self.state(), dumps=lambda o: json.dumps(o, default=float))

    async def api_devices(self, request):
        from .sources import soapy
        devs = await self.loop.run_in_executor(None, soapy.enumerate_devices) if soapy.available() else []
        mods = soapy.loaded_modules() if soapy.available() else []
        return web.json_response(dict(soapy=soapy.available(), devices=devs, modules=mods,
                                      decoders=decoders.status(self.cfg.data)))

    async def api_source(self, request):
        spec = await request.json()
        spec = {k: spec[k] for k in ("kind", "args", "rate", "center", "path", "password", "antenna") if k in spec}
        args = str(spec.get("args") or "").strip()
        spec["args"] = args
        kind = spec.get("kind")
        need = None
        if kind == "rtltcp" and not args.split(":")[0]:
            need = "Enter the rtl_tcp server's address, for example 192.168.1.20:1234"
        elif kind == "kiwi" and not args.split(":")[0]:
            need = "Enter the KiwiSDR's address, for example kiwi.example.org:8073"
        elif kind == "soapy" and "driver=remote" in args and not args.split("remote=")[-1].split(",")[0].strip():
            need = "Enter the SoapyRemote server's address, for example driver=remote,remote=192.168.1.20"
        if need:
            return web.json_response(dict(ok=False, error=need), status=400)
        if spec.get("kind") == "file":
            name = os.path.basename(spec.get("path", ""))
            spec["path"] = os.path.join(self.cfg.recordings_dir, name)
        if self.engine.source and "center" not in spec:
            spec["center"] = self.engine.source.center
        await self.loop.run_in_executor(None, self.engine.start, spec)
        if not self.engine.source_error:
            self.cfg.update({"source": {k: v for k, v in spec.items() if k != "password"}})
        self.broadcast(dict(self.state(), t="init"))
        return web.json_response(dict(ok=not self.engine.source_error, error=self.engine.source_error))

    async def api_config(self, request):
        if request.method == "POST":
            patch = await request.json()
            patch.pop("source", None)
            self.cfg.update(patch)
            self._apply_gpsd()
            self._apply_aprs_is()
            self.broadcast(dict(t="config", config=self.cfg.public(), finder=self.finder.status()))
        return web.json_response(self.cfg.public())

    async def api_location(self, request):
        if request.method == "POST":
            j = await request.json()
            if j.get("grid"):
                lat, lon = from_grid(j["grid"])
            else:
                lat, lon = float(j["lat"]), float(j["lon"])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise web.HTTPBadRequest(text="bad coordinates")
            self.cfg.update({"location": dict(lat=lat, lon=lon, source=j.get("source", "manual"),
                                              label=str(j.get("label", ""))[:80])})
            self._broadcast_location()
        loc = self.cfg["location"]
        return web.json_response(dict(loc, grid=to_grid(loc["lat"], loc["lon"]) if loc.get("lat") is not None else "",
                                      gps=self.gpsd.last if self.gpsd else None))

    def _broadcast_location(self):
        self._apply_aprs_is()
        loc = self.cfg["location"]
        self.broadcast(dict(t="location", location=loc,
                            grid=to_grid(loc["lat"], loc["lon"]) if loc.get("lat") is not None else ""))

    async def _gps_fix(self, fix):
        self.cfg.update({"location": dict(lat=fix["lat"], lon=fix["lon"], source="gps", label="GPS")})
        self._broadcast_location()

    def _apply_aprs_is(self):
        a = self.cfg.data.get("aprs", {})
        loc = self.cfg["location"]
        want = bool(a.get("is_enabled")) and loc.get("lat") is not None
        key = (loc.get("lat"), loc.get("lon"), a.get("radius_km"), self.cfg["station"].get("callsign"))
        if want and (self.aprs_is.task is None or key != self._aprs_key):
            self.aprs_is.start(float(loc["lat"]), float(loc["lon"]), float(a.get("radius_km") or 150),
                               self.cfg["station"].get("callsign", ""))
            self._aprs_key = key
        elif not want and self.aprs_is.task is not None:
            self.aprs_is.stop()

    async def api_data(self, request):
        """Everything the data-mode panels need on load: APRS stations, packets, WSJT and text logs."""
        e = self.engine
        with e.aprs.lock:
            packets = list(e.aprs.packets[-300:])
            messages = list(e.aprs.messages[-100:])
        loc = self.cfg["location"]
        return web.json_response(dict(
            stations=e.aprs.snapshot(), packets=packets, messages=messages,
            aprs_is=dict(status=self.aprs_is.status, filter=self.aprs_is.filter,
                         enabled=bool(self.cfg.data.get("aprs", {}).get("is_enabled")),
                         radius_km=self.cfg.data.get("aprs", {}).get("radius_km", 150),
                         need_location=loc.get("lat") is None),
            wsjt=e.wsjt_log[-400:], text={str(k): v for k, v in e.text_log.items()},
            aircraft=e.aircraft, air_pos=list(e.air_pos.values()), air_msgs=e.air_msgs[-300:],
            ships=list(e.ships.values()), monitor=e.monitors.state(),
            sat_msgs=e.sat_msgs[-300:], iridium=e.iridium,
            tools=dict(decoders.status(self.cfg.data), **monitors.tools(self.cfg.data))),
            dumps=lambda o: json.dumps(o, default=float))

    async def api_monitor(self, request):
        """GET: what is running. POST {kind, band?, region?, cid?}: take over the radio. DELETE: give it back."""
        mm = self.engine.monitors
        try:
            if request.method == "POST":
                j = await request.json()
                st = await self.loop.run_in_executor(None, lambda: mm.start(str(j.get("kind", "")), owner=j.get("cid"),
                                                                            band=j.get("band"), region=j.get("region"),
                                                                            variant=j.get("variant"), freq=j.get("freq")))
                for c in self.clients:
                    if c.cid == j.get("cid") and mm.active and mm.active.get("vfo"):
                        c.listen.add(mm.active["vfo"])
                self.broadcast_vfos()
                return web.json_response(st)
            if request.method == "DELETE":
                st = await self.loop.run_in_executor(None, mm.stop)
                self.broadcast_vfos()
                return web.json_response(st)
        except (RuntimeError, ValueError) as e:
            raise web.HTTPBadRequest(text=str(e))
        return web.json_response(mm.state())

    def _apply_gpsd(self):
        g = self.cfg["gpsd"]
        if g.get("enabled") and not self.gpsd:
            self.gpsd = GPSD(g.get("host", "127.0.0.1"), int(g.get("port", 2947)), self._gps_fix)
            self.gpsd.start()
        elif not g.get("enabled") and self.gpsd:
            self.gpsd.stop()
            self.gpsd = None

    async def api_finder(self, request):
        q = request.query
        loc = self.cfg["location"]
        lat = float(q["lat"]) if "lat" in q else loc.get("lat")
        lon = float(q["lon"]) if "lon" in q else loc.get("lon")
        radius = float(q.get("radius", self.cfg["finder"].get("radius_km", 60)))
        sources = tuple(q.get("sources", "rb,gmrs,rr,builtin").split(","))
        res = await self.finder.search(self.session, lat, lon, radius, sources)
        return web.json_response(res, dumps=lambda o: json.dumps(o, default=str))

    async def api_bandplan(self, request):
        with open(os.path.join(DATA, "bandplan.json")) as f:
            return web.json_response(json.load(f))

    def _bm_load(self):
        try:
            with open(self.bookmarks_path) as f:
                return json.load(f)
        except Exception:
            return []

    async def api_bookmarks(self, request):
        bms = self._bm_load()
        if request.method == "POST":
            j = await request.json()
            items = j if isinstance(j, list) else [j]
            for it in items:
                it = {k: it.get(k) for k in ("freq", "name", "mode", "tone", "category", "notes", "source",
                                              "lat", "lon", "group") if it.get(k) is not None}
                it["id"] = uuid.uuid4().hex[:10]
                bms.append(it)
        elif request.method == "DELETE":
            bid = request.query.get("id")
            bms = [b for b in bms if b.get("id") != bid]
        if request.method != "GET":
            with open(self.bookmarks_path, "w") as f:
                json.dump(bms, f, indent=1)
            self.broadcast(dict(t="bookmarks", bookmarks=bms))
        return web.json_response(bms)

    async def api_recordings(self, request):
        d = self.cfg.recordings_dir
        if request.method == "DELETE":
            name = os.path.basename(request.query.get("name", ""))
            p = os.path.join(d, name)
            if name and os.path.isfile(p):
                os.remove(p)
        files = []
        for root, _, names in os.walk(d):
            for n in names:
                if n.lower().endswith((".wav", ".cu8", ".cs16", ".cf32")):
                    p = os.path.join(root, n)
                    st = os.stat(p)
                    files.append(dict(name=os.path.relpath(p, d), size=st.st_size, mtime=st.st_mtime,
                                      iq="_IQ" in n or not n.endswith(".wav")))
        files.sort(key=lambda f: -f["mtime"])
        return web.json_response(files)

    async def recording_file(self, request):
        name = request.match_info["name"]
        d = os.path.realpath(self.cfg.recordings_dir)
        p = os.path.realpath(os.path.join(d, name))
        if not p.startswith(d + os.sep) or not os.path.isfile(p):
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Content-Disposition": f'attachment; filename="{os.path.basename(p)}"'})

    async def api_eibi(self, request):
        if request.method == "POST" or not self.eibi.rows:
            await self.eibi.load(self.session, force=request.method == "POST")
        lo = float(request.query.get("lo", 0)) / 1e3
        hi = float(request.query.get("hi", 1e12)) / 1e3
        rows = self.eibi.on_air(lo_khz=lo, hi_khz=hi)
        rows.sort(key=lambda r: r["khz"])
        return web.json_response(dict(season=self.eibi.season, count=len(self.eibi.rows), on_air=rows[:400]))

    async def index(self, request):
        return web.FileResponse(os.path.join(WEB, "index.html"), headers={"Cache-Control": "no-cache"})

    async def manual(self, request):
        return web.FileResponse(os.path.join(DOCS, "manual.html"), headers={"Cache-Control": "no-cache"})

    async def manual_redirect(self, request):
        raise web.HTTPFound("/manual/")

    # ------------------------------------------------------------ lifecycle
    async def on_startup(self, app):
        self.loop = asyncio.get_running_loop()
        self.session = aiohttp.ClientSession()
        await self.loop.run_in_executor(None, self.engine.start, None)
        self.meters_task = asyncio.ensure_future(self._meters())
        self._apply_gpsd()
        self._apply_aprs_is()
        if self.cfg["rigctl"].get("enabled"):
            try:
                self.rigctl = RigCtl(self, int(self.cfg["rigctl"].get("port", 4532)))
                await self.rigctl.start()
            except OSError as e:
                log.warning("rigctl: %s", e)

    async def on_cleanup(self, app):
        self.aprs_is.stop()
        self.engine.monitors.stop(restore=False)
        self.engine.stop()
        for v in list(self.engine.vfos.values()):
            self.engine.delete_vfo(v.id)
        await self.session.close()

    def app(self):
        app = web.Application(client_max_size=4 << 20)
        app.on_startup.append(self.on_startup)
        app.on_cleanup.append(self.on_cleanup)
        r = app.router
        r.add_get("/", self.index)
        r.add_get("/ws", self.ws_handler)
        r.add_get("/api/state", self.api_state)
        r.add_get("/api/devices", self.api_devices)
        r.add_post("/api/source", self.api_source)
        r.add_route("*", "/api/config", self.api_config)
        r.add_route("*", "/api/location", self.api_location)
        r.add_get("/api/finder", self.api_finder)
        r.add_get("/api/bandplan", self.api_bandplan)
        r.add_route("*", "/api/bookmarks", self.api_bookmarks)
        r.add_route("*", "/api/recordings", self.api_recordings)
        r.add_get("/recordings/{name:.+}", self.recording_file)
        r.add_route("*", "/api/eibi", self.api_eibi)
        r.add_get("/api/data", self.api_data)
        r.add_route("*", "/api/monitor", self.api_monitor)
        r.add_static("/static/", WEB)
        r.add_get("/sw.js", lambda req: web.FileResponse(os.path.join(WEB, "sw.js"),
                                                          headers={"Service-Worker-Allowed": "/"}))
        r.add_get("/manifest.webmanifest", lambda req: web.FileResponse(os.path.join(WEB, "manifest.webmanifest")))
        # the user manual (docs/manual.html and its images), served by the receiver so it works with no internet
        if os.path.isfile(os.path.join(DOCS, "manual.html")):
            r.add_get("/manual", self.manual_redirect)
            r.add_get("/manual/", self.manual)
            r.add_static("/manual/", DOCS)
        return app
