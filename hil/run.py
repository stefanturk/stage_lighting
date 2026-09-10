#!/usr/bin/env python3
"""Run a HIL scenario and score it against the server's OWN telemetry record.

    hil/run.py --list
    hil/run.py                       # the default suite against a local sim server
    hil/run.py hold-4-sparkle
    hil/run.py --host 192.168.68.60:9000 --i-am-not-at-the-rig

Two things make this different from the probes in scratchpad/:

  1. It does not sample. It drives stimulus, then reads /metrics, which the server has been
     writing at 1Hz all along. Every earlier probe ran its own polling loop and so perturbed
     what it was measuring; none could see a second in which the probe itself was descheduled.

  2. It refuses to touch a rig that isn't simulated unless you say so explicitly. See
     _guard() — a mutation harness that can silently seize the lights during a party is a bug
     in the harness, not a feature of it.
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scenarios import SCENARIOS, by_name, SIM_SPEC          # noqa: E402
from thresholds import THRESHOLDS, FATAL_EVENTS             # noqa: E402


def _url(host, path):
    if not host.startswith("http"):
        host = "http://" + host
    if host.count(":") < 2:
        host += ":9000"
    return host + path


def _get(host, path, timeout=8):
    with urllib.request.urlopen(_url(host, path), timeout=timeout) as r:
        return json.load(r)


def _post(host, path, body=None, timeout=5):
    data = json.dumps(body).encode() if body is not None else b""
    req = urllib.request.Request(_url(host, path), data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except Exception:
        return None


# ── Stimulus streams ──────────────────────────────────────────────────────────

class _Stream(threading.Thread):
    daemon = True

    def __init__(self, host, stop):
        super().__init__()
        self.host, self.stop = host, stop


class HoldStream(_Stream):
    """A union hold with the browser's own 1.5s keepalive.

    This is the faithful model of N fingers on N strips: ONE POST carrying the union, re-sent
    every 1.5s while held, then an empty POST on release. Not N concurrent streams — the UI
    dedupes on the union key, so five fingers and one finger produce the same request rate.
    """

    def __init__(self, host, stop, cells, on_s, off_s):
        super().__init__(host, stop)
        self.cells, self.on_s, self.off_s = cells, on_s, off_s

    def run(self):
        while not self.stop.is_set():
            t_end = time.time() + self.on_s
            while time.time() < t_end and not self.stop.is_set():
                _post(self.host, "/highlight", {"indices": self.cells})
                self.stop.wait(1.5)                      # the UI's HIGHLIGHT_TTL keepalive
            _post(self.host, "/highlight", {"indices": []})
            self.stop.wait(self.off_s)


class TapchaseStream(_Stream):
    """Holding the scene button. A separate server loop from the roll pump, so a separate
    stream — this is the one place concurrency is real rather than an artifact of modelling."""

    def __init__(self, host, stop, on_s, off_s):
        super().__init__(host, stop)
        self.on_s, self.off_s = on_s, off_s

    def run(self):
        while not self.stop.is_set():
            _post(self.host, "/tapchase/start")
            self.stop.wait(self.on_s)
            _post(self.host, "/tapchase/stop")
            self.stop.wait(self.off_s)


class SceneStream(_Stream):
    def __init__(self, host, stop, names, every_s):
        super().__init__(host, stop)
        self.names, self.every_s = names, every_s

    def run(self):
        i = 0
        while not self.stop.is_set():
            _post(self.host, "/scene/" + self.names[i % len(self.names)])
            i += 1
            self.stop.wait(self.every_s)


class PollStream(_Stream):
    """The iPad. Always on, in every scenario: the observer is part of the load, and omitting
    it makes every result optimistic by exactly one 30Hz JSON rebuild."""

    def __init__(self, host, stop, hz):
        super().__init__(host, stop)
        self.dt = 1.0 / max(1, hz)

    def run(self):
        while not self.stop.is_set():
            try:
                _get(self.host, "/state", timeout=4)
            except Exception:
                pass
            self.stop.wait(self.dt)


def _build(host, stop, spec):
    kind = spec[0]
    if kind == "hold":
        return HoldStream(host, stop, spec[1], spec[2], spec[3])
    if kind == "tapchase":
        return TapchaseStream(host, stop, spec[1], spec[2])
    if kind == "scene":
        return SceneStream(host, stop, spec[1], spec[2])
    if kind == "poll":
        return PollStream(host, stop, spec[1])
    return None


# ── Scoring ───────────────────────────────────────────────────────────────────

def _stat(vals, how):
    if not vals:
        return 0.0
    s = sorted(vals)
    if how == "p95":
        return s[min(len(s) - 1, int(0.95 * len(s)))]
    if how == "max":
        return s[-1]
    if how == "min":
        return s[0]
    if how == "mean":
        return sum(s) / len(s)
    if how == "delta":
        return s[-1] - s[0]
    return 0.0


def _hold_drop_pct(payload, times):
    """strip_fps while a hold was open vs while none was. The reported lag as a number."""
    ev = [e for e in payload.get("events", []) if e[1] in ("HOLD", "TAPCHASE")]
    fps = payload["series"].get("strip_fps", [])
    if not ev or not fps:
        return None
    held, idle = [], []
    for i, v in enumerate(fps):
        t = times[i]
        (held if any(e[0] <= t <= e[0] + (e[4] or 0) + 0.5 for e in ev) else idle).append(v)
    if not held or not idle:
        return None
    mh = sorted(held)[len(held) // 2]
    mi = sorted(idle)[len(idle) // 2]
    if mi <= 0:
        return None
    return (1 - mh / mi) * 100.0, mh, mi


def run_scenario(host, sc, out_dir):
    print("\n=== %s (%ds) ===" % (sc["name"], sc["secs"]))
    print("    %s" % sc["why"].replace("%%", "%"))

    # A cursor, NOT the history. `since` past the end of the ring returns empty series with a
    # valid `next`, which is all this needs. A bare /metrics is the one expensive call on the
    # server: snapshot() materialises the WHOLE ring into Python lists before decimating the
    # output to TM_MAX_POINTS — ~48MB at a 12h ring depth, on a box with ~14MB free. Measured
    # 2026-09-10 at 17s and 1.07MB for a ring only an hour deep. Asking for it once per scenario
    # both risked the rig and perturbed the very CPU numbers this harness exists to measure.
    base = _get(host, "/metrics?since=2000000000")
    since = base["next"]
    # `?since=` still returns the full event list, so this cursor stays valid.
    n_events_before = len(base.get("events", []))
    if sc.get("scene"):
        _post(host, "/scene/" + sc["scene"])
    time.sleep(2.0)

    stop = threading.Event()
    streams = [s for s in (_build(host, stop, spec) for spec in sc["streams"]) if s]
    for s in streams:
        s.start()
    try:
        t_end = time.time() + sc["secs"]
        while time.time() < t_end:
            time.sleep(min(5.0, max(0.0, t_end - time.time())))
            left = int(t_end - time.time())
            if left > 0:
                sys.stdout.write("\r    running… %ds left   " % left)
                sys.stdout.flush()
    finally:
        stop.set()
        for s in streams:
            s.join(timeout=3)
        _post(host, "/highlight", {"indices": []})
        _post(host, "/tapchase/stop")
    sys.stdout.write("\r" + " " * 40 + "\r")

    time.sleep(2.0)
    res = _get(host, "/metrics?since=%d" % since)
    series = res.get("series", {})
    n = len(series.get("cpu_load1", []))
    times = [res["now_rel"] - (n - 1 - i) * res["sample_s"] for i in range(n)]
    # Events are returned in full every time, so slice to the ones this run produced.
    new_events = res.get("events", [])[n_events_before:]

    stamp = time.strftime("%Y%m%d_%H%M%S")
    path = os.path.join(out_dir, "hil_%s_%s.json" % (sc["name"], stamp))
    with open(path, "w") as f:
        json.dump({"scenario": sc["name"], "result": res, "events": new_events}, f)

    return _score(sc, series, new_events, times, path)


# Reported, but never failing on their own: cpu_load1 is SYSTEM-WIDE, so on a dev Mac it is
# mostly other applications and on the router it includes the audio child. proc_cpu_pct is the
# process-accurate number and is the one that fails a run.
ADVISORY = {"cpu_load1"}


def _score(sc, series, events, times, path):
    rows, failed = [], []

    def check(key, metric, how, limit, direction, why):
        # -1.0 is the sampler's explicit "not available on this platform" marker (mem_avail_mb
        # off Linux). Scoring it as a real reading made every Mac run fail on memory, which is
        # a bug in the harness, not a finding about the rig.
        vals = [v for v in series.get(metric, []) if v != -1.0]
        if not vals:
            return
        got = _stat(vals, how)
        ok = (got <= limit) if direction == "<=" else (got >= limit)
        rows.append((key, how, got, direction, limit, ok or key in ADVISORY))
        if not ok and key not in ADVISORY:
            failed.append((key, got, limit, why))

    for key, (how, limit, direction, why) in THRESHOLDS.items():
        if key == "strip_fps_drop_pct":
            continue
        metric = key[:-4] if key.endswith("_max") and key[:-4] in series else key
        check(key, metric, how, limit, direction, why)

    drop = _hold_drop_pct({"events": events, "series": series}, times)
    if drop:
        pct, mh, mi = drop
        how, limit, direction, why = THRESHOLDS["strip_fps_drop_pct"]
        ok = pct <= limit
        rows.append(("strip_fps_drop_pct", "max", pct, "<=", limit, ok))
        if not ok:
            failed.append(("strip_fps_drop_pct", pct, limit,
                           "strips updated %.0f/s while held vs %.0f/s idle" % (mh, mi)))

    fatal = [e for e in events if e[1] in FATAL_EVENTS]

    print("    %-24s %-5s %10s      %s" % ("metric", "stat", "value", "limit"))
    for key, how, got, direction, limit, ok in rows:
        mark = "ok" if ok else "FAIL"
        if key in ADVISORY:
            mark += "  (advisory — system-wide, see ADVISORY)"
        print("    %-24s %-5s %10.2f %s %8.2f  %s"
              % (key, how, got, direction, limit, mark))
    if fatal:
        print("    FATAL EVENTS:")
        for e in fatal:
            print("      %s — %s" % (e[1], e[3]))
    print("    saved: %s" % path)

    ok = not failed and not fatal
    print("    RESULT: %s" % ("PASS" if ok else "FAIL"))
    for key, got, limit, why in failed:
        print("      %s = %.2f (limit %.2f)\n        %s" % (key, got, limit, why.replace("%%", "%")))
    return ok


# ── Safety ────────────────────────────────────────────────────────────────────

def _guard(host, args):
    """Refuse to drive a rig that isn't simulated, unless explicitly overridden.

    This is the standing "don't run scripted tests on the live rig while the user is at it"
    rule, enforced instead of written down. Read-only /state, /diag and /metrics are always
    fine; this harness POSTs scenes and holds, which would seize the stage mid-set.
    """
    try:
        # Same ?since= shape run_scenario uses, deliberately. sim_devices is in the payload
        # header either way, and ?events=1 would be marginally cheaper — but the server's
        # non-full metrics cache is keyed on TIME ONLY, not on the request shape, so an
        # events-only body gets served to a ?since= request made inside the same 1s window and
        # that body carries no `next`. Reproduced 2026-09-10: two differently-shaped requests a
        # moment apart came back byte-identical. Using one shape here sidesteps it until the
        # server-side cache key is fixed.
        m = _get(host, "/metrics?since=2000000000", timeout=8)
    except Exception as e:
        print("Cannot reach %s: %s" % (host, e))
        return False
    if m.get("sim_devices"):
        return True
    if args.i_am_not_at_the_rig:
        print("!! Target is a REAL rig. Proceeding because --i-am-not-at-the-rig was passed.")
        return True
    print("Refusing to run: %s is driving REAL lights (sim_devices false)." % host)
    print("This harness POSTs scenes and holds — it would take over the stage.")
    print("Either start a simulated server:")
    print("    python3 stage_lighting.py --sim %s --port 9099" % SIM_SPEC)
    print("    hil/run.py --host 127.0.0.1:9099")
    print("or, if nobody is at the rig, re-run with --i-am-not-at-the-rig.")
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*", help="scenarios to run (default: all but soak)")
    ap.add_argument("--host", default=os.environ.get("RIG_HOST", "127.0.0.1:9099"))
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                  "..", "scratchpad"))
    ap.add_argument("--i-am-not-at-the-rig", action="store_true",
                    help="allow driving a real (non-simulated) rig")
    args = ap.parse_args()

    if args.list:
        for s in SCENARIOS:
            print("  %-16s %4ds  %s" % (s["name"], s["secs"], s["why"].replace("%%", "%")))
        return 0

    if not _guard(args.host, args):
        return 2

    todo = ([by_name(n) for n in args.names] if args.names
            else [s for s in SCENARIOS if s["name"] != "soak"])
    if any(s is None for s in todo):
        print("Unknown scenario. Try --list.")
        return 2

    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    results = [(s["name"], run_scenario(args.host, s, out)) for s in todo]

    print("\n=== summary ===")
    for name, ok in results:
        print("  %-16s %s" % (name, "PASS" if ok else "FAIL"))
    return 0 if all(ok for _, ok in results) else 1


if __name__ == "__main__":
    sys.exit(main())
