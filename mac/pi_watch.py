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

import errno
import ipaddress
import json
import os
import socket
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
<div><div style="font-size:22px;font-weight:700;letter-spacing:1px;color:#f0b84a">Looking for your Pi&hellip;</div>
<div style="margin-top:10px;font-size:15px;color:#999">Lost contact, or not found yet. This page opens the Pi by itself the moment it answers.</div>
<div style="margin-top:18px;font-size:12px;color:#555;max-width:440px;margin-left:auto;margin-right:auto">The lights keep running on the Pi.
Nothing is started on this Mac while the Pi is the one in charge.</div>
<div style="margin-top:26px"><button id="b" hidden style="font:inherit;font-size:13px;padding:9px 18px;border-radius:7px;
border:1px solid #444;background:#111;color:#aaa;cursor:pointer">Run on this Mac instead</button>
<div id="m" style="margin-top:10px;font-size:12px;color:#c66;min-height:16px"></div></div></div>
<script>
 var b = document.getElementById("b"), m = document.getElementById("m");
 function ready() { if (window.pywebview && window.pywebview.api && window.pywebview.api.run_here) b.hidden = false; }
 window.addEventListener("pywebviewready", ready); ready();
 b.onclick = async function () {
   b.disabled = true; b.textContent = "Starting on this Mac\u2026"; m.textContent = "";
   var r; try { r = await window.pywebview.api.run_here(); } catch (e) { r = {ok: false, message: String(e)}; }
   if (!r || !r.ok) { b.disabled = false; b.textContent = "Run on this Mac instead"; m.textContent = (r && r.message) || ""; }
 };
</script></body>"""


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


RESOLVE_S = 8.0       # a .local name can take 5 s to look up on a Mac; that is slow, not a miss
DEADLINE_S = 12.0     # the whole search: lookup budget + one probe


BLOCKED_TEXT = ("This Mac may be keeping Stage Lighting off your network. Open System Settings, Privacy & Security, "
                "Local Network, and turn on Stage Lighting (it can be listed as python). Then quit and reopen this app.")


def network_blocked(bases, connect=socket.create_connection, clock=time.monotonic) -> bool:
    """Is macOS refusing this app the local network? Then a connection to a Pi's saved IP fails at once with "no route to
    host", where a Pi that is off takes seconds and one that said no answers "refused" (seen 2026-12-28)."""
    for base in bases:
        u = urlsplit(base if "//" in base else "http://" + base)
        try:
            if not ipaddress.ip_address(u.hostname or "").is_private:
                continue
        except ValueError:
            continue
        t0 = clock()
        try:
            connect((u.hostname, u.port or 80), timeout=1.0).close()
            return False
        except OSError as e:
            if e.errno == errno.EHOSTUNREACH and clock() - t0 < 0.2:
                return True
    return False


def resolve_name(host: str, port: int):
    """The IPv4 address of a name (None if it doesn't resolve). Can block for seconds: call from a worker thread."""
    try:
        return socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
    except OSError:
        return None


class Prober:
    """A probe for find_pi that looks names up on its own long budget (the search runs each probe in its own thread,
    so a slow lookup delays only that one), then asks the resulting IP with the short timeout. Remembers which IP a
    name turned out to be, so the page can be opened (and saved) by IP."""

    def __init__(self, ask, resolve=None):
        self.ask, self.resolve, self.ips = ask, resolve or (lambda h, p: resolve_name(h, p)), {}

    def __call__(self, url: str) -> bool:
        u = urlsplit(url)
        host = u.hostname or ""
        try:
            ipaddress.ip_address(host)
            literal = True
        except ValueError:
            literal = host == "localhost"
        if literal:
            return bool(self.ask(url))
        ip = self.resolve(host, u.port or 80)
        if not ip:
            return False
        target = "%s://%s%s" % (u.scheme, ip, ":%d" % u.port if u.port else "")
        if not self.ask(target):
            return False
        self.ips[url] = target
        return True


def find(find_pi, cands, prober: Prober, data: str = ""):
    """find_pi over every candidate at once with room for slow lookups. A Pi found by name comes back as its IP
    page, and that IP:port is saved too, so the next start (or another network's lookup trouble) needs no lookup."""
    found = find_pi(cands, prober, deadline=DEADLINE_S)
    if not found:
        return None
    ip = prober.ips.get(found)
    if ip:
        if data:
            remember_seen(data, ip)
        return ip
    return found


def candidates(data: str, extra, base: str = "") -> list:
    """Every address worth asking: the one that last worked, every address ever seen, the names in pi_names.txt,
    then the app's usual ones. Rebuilt on each call: names are looked up afresh, and a network can change."""
    out = []
    for c in [base] + load_seen(data) + load_names(data) + list(extra) + USUAL:
        if c and c.rstrip("/") not in out:
            out.append(c.rstrip("/"))
    return out


def pi_in_use(mem: dict, data: str) -> bool:
    """A Pi has been used from this app before: its address is saved, or the last choice was the Pi (pi.json can hold
    only {"last": "pi"}), or an address has ever answered. Then the app must never fall back to its own lights unasked."""
    return bool(mem.get("pi")) or mem.get("last") == "pi" or bool(load_seen(data))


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
                 sleep=time.sleep, stop=None, start_lost=False, blocked=None, show_note=None):
        self.base, self.data, self.extra = base.rstrip("/"), data, list(extra)
        self.probe, self.find = probe, find
        self.show_lost, self.show_page, self.current_url = show_lost, show_page, current_url
        self.sleep, self.stop = sleep, stop or threading.Event()
        self.lost = bool(start_lost)        # opened on the waiting page: nothing to lose, go straight to looking
        self.route = ""
        self.blocked, self.show_note = blocked or (lambda bases: False), show_note or (lambda text: None)

    def candidates(self) -> list:
        return candidates(self.data, self.extra, self.base)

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
            try:
                if self.blocked(self.candidates()):
                    self.show_note(BLOCKED_TEXT)
            except Exception:
                pass
            return False
        self.base = found.rstrip("/")
        remember_seen(self.data, self.base)
        self.lost = False
        self.show_page(self.base + "/" + self.route)
        return True

    def run(self) -> None:
        misses = MISSES if self.lost else 0
        while not self.stop.is_set():
            if misses < MISSES:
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
