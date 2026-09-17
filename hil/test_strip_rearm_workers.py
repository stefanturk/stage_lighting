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
    eng._strip_reassert_log = {}
    # None, not a dict: the loop treats a CHANGE of uplink SSID as evidence, and starting from
    # None means the first tick sees no change. The uplink trigger is exercised explicitly below
    # rather than being accidentally armed by the first tick of every other phase.
    eng._cached_uplink = None
    eng.rearmed = []
    eng.reasserted = []
    eng._strip_worker_rearm = lambda ip: eng.rearmed.append(ip)
    # _strip_reassert routes through the worker bus when one exists -- that routing is the fix
    # for the blink, so the test has to go through it rather than around it.
    eng._worker_send_all = lambda msg: (eng.reasserted.extend(msg.get("reassert", ())) or True)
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
    # Scale the bridge strip's real wall-clock intervals down to the same fast clock; at their
    # true values none of them would come due inside the test.
    real_rearm_s = sl.StripDriver.BRIDGE_RAZER_REARM_S
    real_idle_s = sl.StripDriver.BRIDGE_RAZER_IDLE_S
    real_miss_s = sl.StripDriver.BRIDGE_RAZER_AFTER_MISS_S
    sl.StripDriver.BRIDGE_RAZER_REARM_S = 0.05        # the rate limit between re-assertions
    sl.StripDriver.BRIDGE_RAZER_AFTER_MISS_S = 0.05   # how long a miss stays "recent"
    # Deliberately NOT scaled down: the idle backstop must stay out of reach for the phases
    # below, or it fires on its own and every "fires only on evidence" check passes for the
    # wrong reason. It is asserted separately, by lowering it at that point.
    sl.StripDriver.BRIDGE_RAZER_IDLE_S = 1e9
    try:
        t = sl.threading.Thread(target=sl.SceneEngine._strip_watchdog_loop, args=(eng,),
                                daemon=True)
        t.start()
        time.sleep(0.2)
        check("a healthy strip is left alone", eng.rearmed == [], "%r" % (eng.rearmed,))
        # THE behaviour the owner asked for, and the one the old code got wrong: with every strip
        # reachable and the uplink steady, there is no reason to touch the strip at all. The
        # previous version re-asserted every 10s regardless, which is what he saw as a blink.
        check("...and gets NO defensive re-assertion with nothing wrong", eng.reasserted == [],
              "%r" % (eng.reasserted,))

        reachable.clear()                             # both strips unplugged
        time.sleep(0.2)
        check("...and an ABSENT strip is not re-armed either", eng.rearmed == [],
              "nothing to re-arm while it is still gone")
        # A missed probe IS evidence: a bridge-hop blip is the leading suspect for what knocks
        # this strip out of streaming mode, and unlike the exit itself, it is observable.
        check("a missing bridge strip DOES get a defensive re-assertion",
              BRIDGE in eng.reasserted,
              "why=%r" % (eng._strip_reassert_log.get(BRIDGE, {}).get("why"),))
        check("...and only for the bridge strip", LOCAL not in eng.reasserted,
              "a blind re-assert visibly re-inits streaming on some SKUs")

        reachable.update([LOCAL, BRIDGE])             # plugged back in
        time.sleep(0.2)
        check("a returning strip IS re-armed under workers", set(eng.rearmed) == {LOCAL, BRIDGE},
              "%r" % (sorted(set(eng.rearmed)),))

        # The shared bridged uplink re-associating is the other real signal. Every bridged light
        # rides that one link, so a change of SSID means the path the strip is reached through
        # was just rebuilt underneath it.
        n_before = len(eng.reasserted)
        eng._cached_uplink = {"ssid": "HomeNet"}
        time.sleep(0.2)
        check("an uplink re-association triggers one",
              len(eng.reasserted) > n_before
              and eng._strip_reassert_log.get(BRIDGE, {}).get("why") == "uplink-change",
              "why=%r" % (eng._strip_reassert_log.get(BRIDGE, {}).get("why"),))

        # And the backstop, which is the whole reason this mechanism may not become purely
        # evidence-driven: a silent streaming-mode exit produces NO evidence by construction, so
        # something unconditional has to remain or the freeze goes back to being indefinite.
        n_before = len(eng.reasserted)
        sl.StripDriver.BRIDGE_RAZER_IDLE_S = 0.05
        time.sleep(0.2)
        check("the slow backstop still fires when nothing else has",
              len(eng.reasserted) > n_before
              and eng._strip_reassert_log.get(BRIDGE, {}).get("why") == "idle-backstop",
              "why=%r" % (eng._strip_reassert_log.get(BRIDGE, {}).get("why"),))
        check("...and the engine's own socket is never used under workers", razer_sends == [],
              "the repaint only happens if the WORKER sends it: %r" % (razer_sends,))
    finally:
        eng._strip_watch_stop.set()
        sl.StripDriver.BRIDGE_RAZER_REARM_S = real_rearm_s
        # All three, or the scaled-down values leak into every later file in the sweep -- these
        # are class attributes, and the suite shares one interpreter per file at best.
        sl.StripDriver.BRIDGE_RAZER_IDLE_S = real_idle_s
        sl.StripDriver.BRIDGE_RAZER_AFTER_MISS_S = real_miss_s
        sl.discover_govee, sl.load_settings, sl._diag_record = (real_discover, real_settings,
                                                               real_diag)

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
