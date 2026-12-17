"""End-to-end smoke test: starts the server on the demo band and checks the API,
spectrum and audio over the WebSocket, receivers, the Finder and (if installed) DSD-FME.

    python tests/smoke_server.py [--port 8099]
Exit code 0 = everything passed."""
import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time

import aiohttp

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}", flush=True)


async def run(port):
    base = f"http://127.0.0.1:{port}"
    async with aiohttp.ClientSession() as s:
        for _ in range(60):
            try:
                async with s.get(base + "/api/state") as r:
                    state = await r.json()
                    break
            except Exception:
                await asyncio.sleep(0.5)
        else:
            check("server starts", False)
            return
        check("server starts", True, f"v{state['version']} source={state['source'].get('label')}")
        async with s.get(base + "/") as r:
            html = await r.text()
            check("web UI served", r.status == 200 and "SIGNAL SEARCH" in html)
        async with s.get(base + "/static/js/app.js") as r:
            check("static JS served", r.status == 200)
        async with s.get(base + "/manual/") as r:
            man = await r.text()
        async with s.get(base + "/manual/img/manual/main.jpg") as r2:
            check("user manual served", r.status == 200 and "User Manual" in man and r2.status == 200)
        async with s.get(base + "/api/devices") as r:
            dev = await r.json()
            check("device list", True, f"soapy={dev['soapy']} devices={len(dev['devices'])} decoders={dev['decoders']}")
        bad = []
        for spec in ({"kind": "rtltcp", "args": ""}, {"kind": "kiwi", "args": " "},
                     {"kind": "soapy", "args": "driver=remote,remote="}):
            async with s.post(base + "/api/source", json=spec) as r:
                j = await r.json()
                if r.status != 400 or "address" not in j.get("error", ""):
                    bad.append((spec, r.status, j))
        check("empty network addresses are rejected with a clear message", not bad, str(bad))
        async with s.get(base + "/api/finder?sources=builtin&radius=50") as r:
            fd = await r.json()
            check("finder (built-in channels)", len(fd["results"]) > 50, f"{len(fd['results'])} channels")
        async with s.ws_connect(base + "/ws") as ws:
            await ws.send_str(json.dumps({"t": "hello", "cid": "smoke"}))
            got = {"init": None, "spec": 0, "audio": 0, "meters": 0}
            t0 = time.time()
            while time.time() - t0 < 12 and not (got["init"] and got["spec"] > 20 and got["audio"] > 20):
                m = await ws.receive(timeout=5)
                if m.type == aiohttp.WSMsgType.BINARY:
                    if m.data[0] == 1:
                        got["spec"] += 1
                    elif m.data[0] == 2:
                        got["audio"] += 1
                elif m.type == aiohttp.WSMsgType.TEXT:
                    d = json.loads(m.data)
                    if d["t"] == "init":
                        got["init"] = d
                    elif d["t"] == "meters":
                        got["meters"] += 1
            check("websocket init", bool(got["init"]))
            check("spectrum frames", got["spec"] > 20, str(got["spec"]))
            check("audio frames", got["audio"] > 20, str(got["audio"]))
            check("meters", got["meters"] > 10, str(got["meters"]))
            vid = got["init"]["vfos"][0]["id"]
            # tune, switch modes, add/remove a receiver
            for mode in ("AM", "USB", "LSB", "CW", "WFM", "SAM", "NFM"):
                await ws.send_str(json.dumps({"t": "vfo.set", "id": vid, "mode": mode}))
            await ws.send_str(json.dumps({"t": "vfo.set", "id": vid, "freq": 146.94e6, "nr": True, "autonotch": True}))
            await ws.send_str(json.dumps({"t": "vfo.new", "freq": 146.52e6, "mode": "NFM"}))
            audio_after = 0
            t0 = time.time()
            errors = []
            while time.time() - t0 < 4:
                m = await ws.receive(timeout=5)
                if m.type == aiohttp.WSMsgType.BINARY and m.data[0] == 2:
                    audio_after += 1
                elif m.type == aiohttp.WSMsgType.TEXT:
                    d = json.loads(m.data)
                    if d["t"] == "event" and d.get("level") == "error":
                        errors.append(d["text"])
            check("mode changes + second receiver", audio_after > 20 and not errors, f"audio={audio_after} errors={errors}")
            # HF band sweep on the demo band
            await ws.send_str(json.dumps({"t": "sweep.start", "lo": 6.9e6, "hi": 10.1e6, "name": "smoke"}))
            sweep = None
            t0 = time.time()
            while time.time() - t0 < 30 and not sweep:
                m = await ws.receive(timeout=10)
                if m.type == aiohttp.WSMsgType.TEXT:
                    d = json.loads(m.data)
                    if d["t"] == "sweep" and d["state"] in ("done", "error"):
                        sweep = d
            ok = bool(sweep and sweep["state"] == "done" and sweep["result"]["signals"])
            check("HF band sweep", ok, f"{len(sweep['result']['signals']) if ok else sweep}")
            # data modes: every one can be selected; ones whose tool is missing say so instead of breaking
            tools = dev["decoders"]
            need = {"APRS": "direwolf", "FT8": "jt9", "FT4": "jt9", "JT65": "jt9", "JT9": "jt9", "WSPR": "wsprd", "JS8": "js8"}
            bad = []
            for mode in ("PSK31", "RTTY", "APRS", "FT8", "FT4", "JT65", "JT9", "WSPR", "JS8"):
                await ws.send_str(json.dumps({"t": "vfo.set", "id": vid, "freq": 14.074e6 if mode != "APRS" else 144.39e6, "mode": mode}))
                errs, t0 = [], time.time()
                while time.time() - t0 < 1.2:
                    try:
                        m = await ws.receive(timeout=1.2)
                    except asyncio.TimeoutError:
                        break
                    if m.type == aiohttp.WSMsgType.TEXT:
                        d = json.loads(m.data)
                        if d["t"] == "event" and d.get("level") == "error":
                            errs.append(d["text"])
                expected = mode in need and not tools.get(need[mode])
                if bool(errs) != expected:
                    bad.append(f"{mode}: {errs or 'no missing-tool message'}")
            check("data modes switch cleanly", not bad, str(bad))
            async with s.get(base + "/api/data") as r:
                dd = await r.json()
                check("data-mode history API", r.status == 200 and "stations" in dd and "wsjt" in dd)
            await ws.send_str(json.dumps({"t": "vfo.set", "id": vid, "freq": 146.94e6, "mode": "NFM"}))
            # radio take-over (monitors): AIS on the demo radio, then give it back
            async with s.post(base + "/api/monitor", json={"kind": "AIS", "cid": got["init"].get("cid")}) as r:
                st = await r.json() if r.status == 200 else {"error": await r.text()}
            async with s.get(base + "/api/state") as r:
                c1 = (await r.json())["center"]
            async with s.delete(base + "/api/monitor") as r:
                st2 = await r.json()
            async with s.get(base + "/api/state") as r:
                c2 = (await r.json())["center"]
            check("AIS monitor takes the radio and gives it back", st.get("active") == "AIS" and abs(c1 - 162.25e6) < 1e3
                  and st2.get("active") is None and abs(c2 - 162.25e6) > 1e5, f"{st} {c1} {c2}")
            async with s.post(base + "/api/monitor", json={"kind": "ADSB"}) as r:
                check("ADS-B refused on a radio that can't reach 1090 MHz", r.status == 400, await r.text())
            # digital decoder (only if DSD-FME is installed)
            if dev["decoders"].get("dsd"):
                await ws.send_str(json.dumps({"t": "vfo.set", "id": vid, "freq": 146.94e6, "mode": "DMR"}))
                running, errs = False, []
                t0 = time.time()
                while time.time() - t0 < 8:
                    m = await ws.receive(timeout=5)
                    if m.type == aiohttp.WSMsgType.TEXT:
                        d = json.loads(m.data)
                        if d["t"] == "meters":
                            mm = [x for x in d["m"] if x["id"] == vid]
                            running = running or bool(mm and mm[0]["dec_running"])
                        if d["t"] == "event" and d.get("level") == "error":
                            errs.append(d["text"])
                check("DSD-FME decoder starts and keeps running", running and not errs, f"errors={errs}")
            else:
                print("[SKIP] DSD-FME not installed")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    a = ap.parse_args()
    cfgdir = tempfile.mkdtemp()
    cfg = os.path.join(cfgdir, "config.json")
    # keep the installed decoder path, if any, from the user's real config
    env = dict(os.environ)
    real = None
    try:
        sys.path.insert(0, ROOT)
        from signalsearch.config import Config
        real = Config().data["decoders"].get("dsd_path")
    except Exception:
        pass
    with open(cfg, "w") as f:
        json.dump({"decoders": {"dsd_path": real or ""}, "rigctl": {"enabled": False},
                   "recordings_dir": os.path.join(cfgdir, "rec")}, f)
    log = open(os.path.join(cfgdir, "server.log"), "w")
    proc = subprocess.Popen([sys.executable, "-m", "signalsearch", "--demo", "--port", str(a.port), "--config", cfg],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        asyncio.run(run(a.port))
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except Exception:
            proc.kill()
        log.close()
        txt = open(os.path.join(cfgdir, "server.log")).read()
        bad = [l for l in txt.splitlines() if "Traceback" in l or "ERROR" in l]
        check("server log has no errors", not bad, "\n" + txt[-3000:] if bad else "")
    print(f"\n{sum(results)}/{len(results)} checks passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
