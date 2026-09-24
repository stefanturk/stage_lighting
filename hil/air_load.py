#!/usr/bin/env python3
"""Air load test: add fake strips on top of the real rig and catch their traffic on this laptop.

The Pi drives N fake strips exactly like real ones and really sends their packets over the wifi,
but to THIS machine instead of to a light (see SceneEngine.air_test_start). The real lights keep
their normal traffic. This script is the catcher: it counts what arrives and reports the count
back, so the Pi can put "how much the air lost" on the Health panel next to how the real lights
are doing. It also prints one line every 5 seconds.

Run it from a laptop joined to travel router wifi on the 2.4 GHz band (the lights' band):

    python3 hil/air_load.py --strips 20
    python3 hil/air_load.py --ramp 5,10,20,40          # step up every 2 minutes
    python3 hil/air_load.py --strips 10 --minutes 3
    python3 hil/air_load.py --strips 40 --sizes mixed  # 4 to 52 segments, like a real rig

Ctrl-C ends it and puts the rig back. If this laptop sleeps or leaves, the Pi ends the test on
its own about 30 seconds later.
"""
import argparse
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORT_S = 5.0
HELLO = b"stage-air-hello"
TROUBLE_KINDS = ("LIGHT-DROP", "STRIP-REARM", "STALL", "SCENE-CRASH", "STRIP-WORKER", "BRIDGE-DOWN")


class Pi(object):
    def __init__(self, host, port, token):
        self.base = "http://%s:%d" % (host, port)
        self.token = token

    def post(self, path, body):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                     headers={"X-Auth-Token": self.token,
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            out = json.loads(r.read())
        if isinstance(out, dict) and out.get("error"):
            raise RuntimeError(out["error"])
        return out

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r:
            return json.loads(r.read())


class Catcher(object):
    """Counts every packet that arrives. Hello packets are counted separately so the handshake
    can't be mistaken for test traffic."""

    def __init__(self, port):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        except OSError:
            pass
        self.sock.bind(("0.0.0.0", port))
        self.sock.settimeout(0.5)
        self.port = self.sock.getsockname()[1]
        self.received = 0
        self.hello = 0
        self.stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stop:
            try:
                data = self.sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            if data.startswith(HELLO):
                self.hello += 1
            else:
                self.received += 1


def _token():
    with open(os.path.join(ROOT, "secrets.local.json")) as f:
        return json.load(f)["deploy_auth_token"]


def _my_address(host, port):
    """The address the Pi should send to: whichever one this machine uses to reach it."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, port))
        return s.getsockname()[0]
    finally:
        s.close()


def _wifi_band():
    """'2GHz', '5GHz', '6GHz' or None if it can't tell (not a Mac, or not on wifi)."""
    if platform.system() != "Darwin":
        return None
    try:
        out = subprocess.run(["system_profiler", "SPAirPortDataType"], capture_output=True,
                             text=True, timeout=20).stdout
    except Exception:
        return None
    cur = out.split("Current Network Information:", 1)
    if len(cur) < 2:
        return None
    m = re.search(r"Channel:\s*\d+\s*\((\dGHz)", cur[1])
    return m.group(1) if m else None


def _trouble_counts(events, since_rel):
    counts = {}
    for e in events:
        if e[0] >= since_rel and e[1] in TROUBLE_KINDS:
            counts[e[1]] = counts.get(e[1], 0) + (e[5] if len(e) > 5 and e[5] else 1)
    return counts


# A fixed, repeatable spread for --sizes mixed: 40 strips from 4 to 52 segments, even and odd,
# with duplicates — closer to a real rig of mixed strips than forty identical 15s. 1,079 in all.
MIXED_SIZES = [4, 5, 6, 7, 8, 9, 10, 12, 12, 13, 15, 15, 16, 18, 20, 21, 22, 24, 24, 25,
               27, 28, 30, 31, 33, 35, 36, 36, 38, 40, 41, 42, 42, 44, 45, 45, 48, 49, 51, 52]


def _sizes(arg):
    """--sizes: "" (use --segments), "mixed", or a comma list like 4,15,52."""
    if not arg:
        return None
    if arg == "mixed":
        return list(MIXED_SIZES)
    return [int(x) for x in arg.split(",") if x.strip()]


def _bridge_word(health):
    """The Health panel's BRIDGE tile in a few characters, for the running printout."""
    b = (health or {}).get("bridge")
    if not b or b.get("state") == "unknown":
        return "-"
    if b.get("state") == "down":
        return "DOWN"
    rtt, loss = b.get("rtt_ms"), b.get("loss_pct")
    return "%s%s%s" % ("-" if rtt is None else "%.0fms" % rtt,
                       "" if loss is None else " %.0f%%" % loss,
                       " WEAK" if b.get("state") == "weak" else "")


def _latest(series, name):
    vals = [v for v in (series.get(name) or []) if v is not None]
    return vals[-1] if vals else None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="192.168.8.161", help="the Pi (default 192.168.8.161)")
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--strips", type=int, default=20, help="fake strips to add (1-64)")
    ap.add_argument("--segments", type=int, default=15, help="segments per fake strip")
    ap.add_argument("--sizes", default="",
                    help='"mixed" (40 strips, 4-52 segments) or a list like 4,15,52 (repeats)')
    ap.add_argument("--minutes", type=float, default=10.0, help="stop after this long")
    ap.add_argument("--ramp", default="", help="e.g. 5,10,20,40: step up through these counts")
    ap.add_argument("--step-minutes", type=float, default=2.0, help="time per --ramp step")
    ap.add_argument("--catch-port", type=int, default=49777)
    ap.add_argument("--any-band", action="store_true",
                    help="run even if this laptop is not on 2.4 GHz")
    args = ap.parse_args()

    steps = [int(x) for x in args.ramp.split(",") if x.strip()] if args.ramp else [args.strips]
    step_s = args.step_minutes * 60.0 if args.ramp else args.minutes * 60.0

    band = _wifi_band()
    if band and band != "2GHz" and not args.any_band:
        sys.exit("This laptop is on the %s band; the lights use 2.4 GHz, so the test would "
                 "measure the wrong lane. Rejoin on 2.4 GHz (or pass --any-band)." % band)
    if band is None:
        print("(couldn't tell which wifi band this laptop is on; carrying on)")

    pi = Pi(args.host, args.port, _token())
    me = _my_address(args.host, args.port)
    catcher = Catcher(args.catch_port)
    print("catcher listening on %s:%d" % (me, catcher.port))

    # Handshake: can the Pi's packets reach us at all? A blocked firewall and a wrong address
    # both look like 100% loss, which is not a finding about the air.
    pi.post("/air", {"hello": [me, catcher.port]})
    t_end = time.time() + 3.0
    while catcher.hello == 0 and time.time() < t_end:
        time.sleep(0.1)
    if catcher.hello == 0:
        catcher.stop = True
        sys.exit("No test packets arrived from the Pi. If macOS asked about incoming "
                 "connections for Python, click Allow and run this again (System Settings > "
                 "Network > Firewall).")
    print("handshake ok (%d/5 hello packets arrived)" % catcher.hello)

    awake = None
    if shutil.which("caffeinate"):
        awake = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])

    rows = []
    try:
        start_rel = pi.get("/metrics?events=1").get("now_rel", 0.0)
        for n in steps:
            st = pi.post("/air", {"strips": n, "segments": args.segments,
                                  "sizes": _sizes(args.sizes), "catcher": [me, catcher.port]})
            if "error" in st:
                sys.exit("the Pi refused: %s" % st["error"])
            sz = st.get("sizes") or [st["segments"]] * st["strips"]
            print("\n%d fake strips (%d segments%s) on top of the real rig"
                  % (st["strips"], sum(sz),
                     "" if len(set(sz)) == 1 else ", %d to %d each" % (min(sz), max(sz))))
            print("  %-8s %-9s %-9s %-7s %-8s %-13s %s" % ("time", "sent/s", "lost", "Pi CPU",
                                                         "strip Hz", "bridge",
                                                         "real-light trouble"))
            step_t0 = time.time()
            step_rel0 = pi.get("/metrics?events=1").get("now_rel", 0.0)
            prev_sent, prev_t, nxt = None, time.time(), 0
            sent0, rx0 = st["sent"], catcher.received
            worst = 0.0
            while time.time() - step_t0 < step_s:
                time.sleep(REPORT_S)
                st = pi.post("/air/catch", {"received": catcher.received})
                if not st.get("running"):
                    print("  the Pi ended the test (Map opened, or a restart)")
                    return
                m = pi.get("/metrics?since=%d" % nxt)
                nxt = m.get("next", nxt)
                series = m.get("series") or {}
                now = time.time()
                rate = ((st["sent"] - prev_sent) / (now - prev_t)) if prev_sent is not None else 0
                prev_sent, prev_t = st["sent"], now
                lost = st.get("last_loss_pct")
                if lost is not None:
                    worst = max(worst, lost)
                trouble = _trouble_counts(m.get("events") or [], step_rel0)
                cpu = _latest(series, "proc_cpu_pct")
                hz = _latest(series, "flush_hz")
                print("  %-8s %-9s %-9s %-7s %-8s %-13s %s" % (
                    "%dm%02ds" % divmod(int(now - step_t0), 60),
                    "%.0f" % rate if rate else "-",
                    "-" if lost is None else "%.1f%%" % lost,
                    "-" if cpu is None else "%.0f%%" % cpu,
                    "-" if hz is None else "%.0f" % hz,
                    _bridge_word(m.get("health")),
                    ", ".join("%s %d" % kv for kv in sorted(trouble.items())) or "none"))
            ev = pi.get("/metrics?events=1").get("events") or []
            d_sent = st["sent"] - sent0
            loss = (100.0 * max(0.0, 1.0 - float(catcher.received - rx0) / d_sent)
                    if d_sent > 0 else None)
            rows.append((n, loss, worst, _trouble_counts(ev, step_rel0)))
    except KeyboardInterrupt:
        print("\nstopping…")
    finally:
        try:
            out = pi.post("/air", {"off": True, "why": "stopped from the laptop"})
            print("\n" + out.get("summary", "test stopped"))
        except Exception as e:
            print("\ncouldn't reach the Pi to stop the test (%s); it stops itself within 30s" % e)
        catcher.stop = True
        if awake is not None:
            awake.terminate()
    if len(rows) > 1:
        print("\n  %-7s %-9s %-9s %s" % ("strips", "lost", "worst", "real-light trouble"))
        for n, loss, worst, trouble in rows:
            print("  %-7d %-9s %-9s %s" % (
                n, "-" if loss is None else "%.1f%%" % loss, "%.1f%%" % worst,
                ", ".join("%s %d" % kv for kv in sorted(trouble.items())) or "none"))
    try:
        ev = pi.get("/metrics?events=1").get("events") or []
        total = _trouble_counts(ev, start_rel)
        print("\nreal-light trouble during the whole test: %s"
              % (", ".join("%s %d" % kv for kv in sorted(total.items())) or "none"))
    except Exception:
        pass


if __name__ == "__main__":
    main()
