#!/usr/bin/env python3
"""A strip that power-cycles must rejoin the stream — including when workers own the wire.

The 2026-09-08 bug: two strips were unplugged, came back, answered discovery (so `offline` stayed
clean and the UI said connected/mapped) and sat dark indefinitely. The re-arm that exists for
exactly this — _strip_watchdog_loop, which notices a strip miss its probes and then answer again,
and re-sends the razer activation its power cycle wiped — had been a complete no-op since
STRIP_WORKERS went to 1 the day before.

Why: it asked `self.strips._razer_t` which strips were armed. `_razer_t` is written by whichever
driver actually put the razer-ON on the wire, and with workers that is a driver in ANOTHER
PROCESS. So this process's copy is empty, `armed` is empty, and the loop `continue`s on every
tick. No error, no log line, no telemetry — the watchdog just stops watching.

That makes this a test about a source of truth, not about a timing bug, so it pins both halves:
the accessor answers correctly in both process layouts, and the loop built on it really does
re-arm a returning strip when workers are driving.

    python3 hil/test_strip_rearm_workers.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

LOCAL = "192.168.8.102"      # a strip on the router's own AP
BRIDGE = "192.168.68.60"     # a strip across the HomeNet bridge (tighter miss threshold)


class _Bus(object):
    """Just the one field the engine reads: which strip is attached to which worker slot."""

    def __init__(self, ips):
        self.slot_of = {ip: i for i, ip in enumerate(ips)}


def _engine(bus):
    eng = sl.SceneEngine.__new__(sl.SceneEngine)
    eng.strips = sl.StripDriver()
    eng._strip_bus = bus
    eng._simulated = False
    eng._sim_devices = None
    eng._mapping_active = False
    eng._strip_delay = {LOCAL: 0.0, BRIDGE: 0.0}
    eng._bridge_strip_ips = set()
    eng._strip_watch_stop = sl.threading.Event()
    eng.rearmed = []
    eng._strip_worker_rearm = lambda ip: eng.rearmed.append(ip)
    return eng


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-56s %s" % ("ok" if ok else "FAIL", name, detail))

    print("the source of truth, in both process layouts")
    solo = _engine(None)
    solo.strips._razer_t = {LOCAL: time.monotonic()}
    check("with no workers, the local driver's armed set is used",
          solo._armed_strip_ips() == [LOCAL])

    eng = _engine(_Bus([LOCAL, BRIDGE]))
    check("with workers, the bus's attached strips are used",
          eng._armed_strip_ips() == sorted([LOCAL, BRIDGE]))
    # The guard that proves this test would have failed against the broken code.
    check("...and the OLD rule really was empty there", list(eng.strips._razer_t) == [],
          "this is why the watchdog went silent")

    print("the loop, with workers driving")
    real_discover, real_settings, real_diag = (sl.discover_govee, sl.load_settings,
                                               sl._diag_record)
    reachable = {LOCAL, BRIDGE}                       # both strips are on the LAN
    sl.discover_govee = lambda **kw: list(reachable)
    sl.load_settings = lambda: {"bridge_prefixes": ["192.168.68."]}
    sl._diag_record = lambda *a, **k: None
    razer_sends = []
    eng.strips._send_razer = lambda ip, pt: razer_sends.append(ip)
    eng.STRIP_WATCH_S = 0.02                          # spin the loop fast
    # Scale the bridge strip's 10s defensive cadence down to the same fast clock. It is a real
    # wall-clock interval on the rig; here it would simply never come due inside the test.
    real_rearm_s = sl.StripDriver.BRIDGE_RAZER_REARM_S
    sl.StripDriver.BRIDGE_RAZER_REARM_S = 0.05
    try:
        t = sl.threading.Thread(target=sl.SceneEngine._strip_watchdog_loop, args=(eng,),
                                daemon=True)
        t.start()
        time.sleep(0.2)
        check("a healthy strip is left alone", eng.rearmed == [], "%r" % (eng.rearmed,))

        reachable.clear()                             # both strips unplugged
        time.sleep(0.2)
        check("...and an ABSENT strip is not re-armed either", eng.rearmed == [],
              "nothing to re-arm while it is still gone")

        reachable.update([LOCAL, BRIDGE])             # plugged back in
        time.sleep(0.2)
        check("a returning strip IS re-armed under workers", set(eng.rearmed) == {LOCAL, BRIDGE},
              "%r" % (sorted(set(eng.rearmed)),))

        # The bridge strip's unconditional defensive re-assertion (a silent streaming-mode exit
        # never registers a miss at all) also rides on the armed list, so it died with it.
        check("the bridge strip's defensive razer-ON still fires", BRIDGE in razer_sends)
        check("...and only for the bridge strip", LOCAL not in razer_sends,
              "a blind re-arm visibly re-inits streaming on some SKUs")
    finally:
        eng._strip_watch_stop.set()
        sl.StripDriver.BRIDGE_RAZER_REARM_S = real_rearm_s
        sl.discover_govee, sl.load_settings, sl._diag_record = (real_discover, real_settings,
                                                               real_diag)

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
