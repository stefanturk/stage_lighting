"""Keeps the Mac app tied to a Pi it has opened as a control room.

The window shows the Pi's page. If the Pi stops answering (the Mac lost wifi, changed network, the Pi
rebooted) this swaps the dead page for a plain "Lost contact with the Pi, reconnecting..." page and keeps
asking every address the Pi has ever answered on, over and over with a gentle back-off, until one answers;
then it opens that page again (same view when the address carries a #route). It NEVER starts anything on
this Mac: no engine, no DMX, no Govee. Two senders on one rig fight, so while the Pi is the one running, this
Mac stays a window. It is deliberately small and knows nothing about the lights, so the Video Streamer
launcher can use the same file.
"""
from __future__ import annotations

import json
import os
import threading
import time
from urllib.parse import urlsplit

SEEN_FILE = "pi_seen.json"
SEEN_MAX = 8
POLL_S = 3.0              # how often a connected Pi is checked
MISSES = 3                # checks in a row that must fail before the page is swapped (a slow answer is not a loss)
BACKOFF_FIRST_S = 2.0
BACKOFF_MAX_S = 20.0
NAMES_FILE = "pi_names.txt"   # optional, one name or address per line (e.g. the router's .lan name), kept out of the source
USUAL = ["raspberrypi.local:9000", "192.168.8.161:9000"]

LOST_HTML = """<!doctype html><meta charset="utf-8"><title>Stage Lighting</title>
<body style="margin:0;background:#050505;color:#ccc;font-family:-apple-system,Helvetica,Arial,sans-serif;
display:flex;height:100vh;align-items:center;justify-content:center;text-align:center">
<div><div style="font-size:22px;font-weight:700;letter-spacing:1px;color:#f0b84a">Lost contact with the Pi</div>
<div style="margin-top:10px;font-size:15px;color:#999">Reconnecting&hellip; this page opens again by itself.</div>
<div style="margin-top:18px;font-size:12px;color:#555;max-width:420px">The lights keep running on the Pi.
Nothing is started on this Mac while the Pi is the one in charge.</div></div></body>"""


def load_seen(data: str) -> list:
    try:
        with open(os.path.join(data, SEEN_FILE)) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return []
    return [s for s in d if isinstance(s, str) and s.strip()][:SEEN_MAX] if isinstance(d, list) else []


def load_names(data: str) -> list:
    try:
        with open(os.path.join(data, NAMES_FILE)) as f:
            return [l.strip() for l in f if l.strip() and not l.lstrip().startswith("#")][:16]
    except OSError:
        return []


def remember_seen(data: str, base: str) -> None:
    """Most recent first, each address once: the Pi's address on every network it has answered on."""
    base = base.rstrip("/")
    seen = [base] + [s for s in load_seen(data) if s != base]
    try:
        os.makedirs(data, exist_ok=True)
        tmp = os.path.join(data, SEEN_FILE + ".tmp")
        with open(tmp, "w") as f:
            json.dump(seen[:SEEN_MAX], f)
        os.replace(tmp, os.path.join(data, SEEN_FILE))
    except OSError:
        pass


def route_of(url: str) -> str:
    """The #route part of a page address, so the same view can be reopened ("" if none)."""
    try:
        frag = urlsplit(url or "").fragment
    except ValueError:
        return ""
    return "#" + frag if frag else ""


class PiWatch:
    """show_lost() / show_page(url) / current_url() are the window; probe(base) says whether a Pi answers there;
    find(candidates) returns the first base that does (or None). Nothing here can start the lights."""

    def __init__(self, base, data, extra, probe, find, show_lost, show_page, current_url,
                 sleep=time.sleep, stop=None):
        self.base, self.data, self.extra = base.rstrip("/"), data, list(extra)
        self.probe, self.find = probe, find
        self.show_lost, self.show_page, self.current_url = show_lost, show_page, current_url
        self.sleep, self.stop = sleep, stop or threading.Event()
        self.lost = False
        self.route = ""

    def candidates(self) -> list:
        """Rebuilt on every attempt: the address that last worked, every address ever seen, then the names in pi_names.txt, then the usual
        names. Names are looked up afresh each time, because a DHCP address or a wifi network can change."""
        out = []
        for c in [self.base] + load_seen(self.data) + load_names(self.data) + self.extra + USUAL:
            if c and c.rstrip("/") not in out:
                out.append(c.rstrip("/"))
        return out

    def _grab_route(self) -> None:
        try:
            self.route = route_of(self.current_url()) or self.route
        except Exception:
            pass

    def step(self, misses: int) -> int:
        """One check of a connected Pi. Returns the new count of failed checks in a row."""
        if self.probe(self.base):
            return 0
        misses += 1
        if misses == MISSES:
            self._grab_route()
            self.lost = True
            self.show_lost()
        return misses

    def reconnect(self) -> bool:
        """Ask every candidate; True once one answers and its page is opened. One attempt."""
        found = self.find(self.candidates())
        if not found:
            return False
        self.base = found.rstrip("/")
        remember_seen(self.data, self.base)
        self.lost = False
        self.show_page(self.base + "/" + self.route)
        return True

    def run(self) -> None:
        misses = 0
        while not self.stop.is_set():
            self.sleep(POLL_S)
            misses = self.step(misses)
            if misses < MISSES:
                continue
            delay = BACKOFF_FIRST_S
            while not self.stop.is_set():          # forever, gently: no give-up, and no fallback to running here
                if self.reconnect():
                    misses = 0
                    break
                self.sleep(delay)
                delay = min(delay * 1.5, BACKOFF_MAX_S)
