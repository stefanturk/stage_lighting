#!/usr/bin/env python3
"""
Stage Lighting Controller
Usage: python3 server.py [--bulbs 192.168.68.62] [--port 8080]
"""

import argparse
import colorsys
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


# ── Tap Tempo ─────────────────────────────────────────────────────────────────

class TapTempo:
    DEFAULT_BPM = 100.0
    MAX_TAPS = 4
    RESET_AFTER = 4.0  # seconds of silence resets tap history

    def __init__(self):
        self._taps = []

    def tap(self):
        now = time.time()
        if self._taps and now - self._taps[-1] > self.RESET_AFTER:
            self._taps = []
        self._taps.append(now)
        if len(self._taps) > self.MAX_TAPS:
            self._taps = self._taps[-self.MAX_TAPS:]
        return round(self.bpm, 1)

    @property
    def bpm(self):
        if len(self._taps) < 2:
            return self.DEFAULT_BPM
        deltas = [self._taps[i] - self._taps[i - 1] for i in range(1, len(self._taps))]
        return 60.0 / (sum(deltas) / len(deltas))

    @property
    def beat_seconds(self):
        return 60.0 / self.bpm


# ── Govee Driver ──────────────────────────────────────────────────────────────

class GoveeDriver:
    PORT = 4003

    def __init__(self, bulb_ips):
        self.bulb_ips = bulb_ips

    def set_all(self, r, g, b, on=True):
        for ip in self.bulb_ips:
            self._udp(ip, {"msg": {"cmd": "turn", "data": {"value": 1 if on else 0}}})
            if on:
                self._udp(ip, {"msg": {"cmd": "colorwc", "data": {
                    "color": {"r": r, "g": g, "b": b},
                    "colorTemInKelvin": 0,
                }}})

    def _udp(self, ip, cmd):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.sendto(json.dumps(cmd).encode(), (ip, self.PORT))
        s.close()


# ── Scene Engine ──────────────────────────────────────────────────────────────

class SceneEngine:
    RAINBOW_SECONDS = 20.0
    RAINBOW_STEP = 0.15       # update color every N seconds
    ALTERNATE_BEATS = 4       # switch color every N beats

    def __init__(self, driver: GoveeDriver, tap: TapTempo):
        self.driver = driver
        self.tap = tap
        self._stop = threading.Event()
        self._thread = None
        self.current = "off"

    def set_scene(self, name):
        self._kill()
        self.current = name
        if name == "off":
            self.driver.set_all(0, 0, 0, on=False)
        elif name == "rainbow":
            self._start(self._rainbow_loop)
        elif name == "alternate":
            self._start(self._alternate_loop)

    def _kill(self):
        if self._thread and self._thread.is_alive():
            self._stop.set()
            self._thread.join(timeout=2)
        self._stop.clear()

    def _start(self, fn):
        self._thread = threading.Thread(target=fn, daemon=True)
        self._thread.start()

    def _rainbow_loop(self):
        steps = int(self.RAINBOW_SECONDS / self.RAINBOW_STEP)
        i = 0
        while not self._stop.is_set():
            hue = (i % steps) / steps
            r, g, b = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
            self.driver.set_all(int(r * 255), int(g * 255), int(b * 255))
            self._stop.wait(self.RAINBOW_STEP)
            i += 1

    def _alternate_loop(self):
        palette = [(0, 0, 255), (255, 255, 255)]  # blue, white
        i = 0
        while not self._stop.is_set():
            self.driver.set_all(*palette[i % 2])
            i += 1
            self._stop.wait(self.tap.beat_seconds * self.ALTERNATE_BEATS)


# ── HTTP Server ───────────────────────────────────────────────────────────────

def make_handler(engine: SceneEngine, tap: TapTempo):
    ui_file = Path(__file__).parent / "ui" / "index.html"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/":
                self._file(ui_file, "text/html")
            elif self.path == "/state":
                self._json({"scene": engine.current, "bpm": round(tap.bpm, 1)})
            else:
                self.send_response(404); self.end_headers()

        def do_POST(self):
            if self.path.startswith("/scene/"):
                name = self.path.removeprefix("/scene/")
                engine.set_scene(name)
                self._json({"scene": engine.current, "bpm": round(tap.bpm, 1)})
            elif self.path == "/tap":
                bpm = tap.tap()
                self._json({"bpm": bpm})
            else:
                self.send_response(404); self.end_headers()

        def _json(self, data):
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", len(body))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def _file(self, path, mime):
            body = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", len(body))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            print(f"  {fmt % args}")

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bulbs", default="192.168.68.62",
                    help="Comma-separated bulb IPs (default: 192.168.68.62)")
    ap.add_argument("--port", type=int, default=8080)
    args = ap.parse_args()

    ips = [ip.strip() for ip in args.bulbs.split(",")]
    driver = GoveeDriver(ips)
    tap = TapTempo()
    engine = SceneEngine(driver, tap)

    print(f"Stage Lighting")
    print(f"  Bulbs : {ips}")
    print(f"  UI    : http://localhost:{args.port}")
    print(f"  BPM   : {tap.DEFAULT_BPM} (default until tapped)")

    HTTPServer(("", args.port), make_handler(engine, tap)).serve_forever()


if __name__ == "__main__":
    main()
