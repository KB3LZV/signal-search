"""python3 -m signalsearch [--port 8073] [--config path] [--demo]"""
from __future__ import annotations

import argparse
import logging
import socket

from aiohttp import web

from . import __version__
from .config import Config
from .server import Server


def lan_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return sorted(ips) or ["127.0.0.1"]


def main():
    ap = argparse.ArgumentParser(prog="signal-search", description="Signal Warden · Signal Search web SDR")
    ap.add_argument("--config", help="config file (default ~/.config/signal-search/config.json)")
    ap.add_argument("--host")
    ap.add_argument("--port", type=int)
    ap.add_argument("--demo", action="store_true", help="start with the built-in demo band")
    ap.add_argument("--open", action="store_true", help="open the interface in the default web browser")
    ap.add_argument("--verbose", "-v", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = Config(a.config)
    if a.demo:
        cfg.data["source"] = {"kind": "demo", "center": 146.7e6, "rate": 2.048e6}
    host = a.host or cfg["http"]["host"]
    port = a.port or cfg["http"]["port"]
    srv = Server(cfg)
    print(f"\n  Signal Warden - Signal Search {__version__}")
    print(f"  On this computer:  http://localhost:{port}/")
    for ip in lan_ips():
        print(f"  Other devices:     http://{ip}:{port}/")
    print()
    if a.open:
        import threading
        import webbrowser
        threading.Timer(2.5, lambda: webbrowser.open(f"http://localhost:{port}/")).start()
    web.run_app(srv.app(), host=host, port=port, print=None, access_log=None)


if __name__ == "__main__":
    main()
