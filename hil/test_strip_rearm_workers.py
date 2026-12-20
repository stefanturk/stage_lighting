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

2026-09-16 adds the other half: this loop must send NO razer-ON of its own. It used to re-assert
one at every bridge-subnet strip every 10s, to bound a freeze it cannot detect. That blinked the
rope it was pointed at, once per resend, forever — a redundant razer-ON visibly re-inits the
H61D3, and the A/B that cleared the mechanism as safe had measured an H618F at the same address
months earlier. Recovery is manual now (POST /strips/resync), so the ABSENCE of that packet is
the behaviour worth pinning: nothing else makes it visible until someone reports a blink.

    python3 hil/test_strip_rearm_workers.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

LOCAL = "192.168.8.102"      # a strip on the router's own AP
BRIDGE = "192.168.68.60"     # a strip across the the home network bridge (tighter miss threshold)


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
    # Stamped by the watchdog for the health monitor to consult (_strip_answering_now).
    eng._strip_probe_ok_t = {}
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
    real_ping = sl._icmp_alive
    reachable = {LOCAL, BRIDGE}                       # both strips are on the LAN
    pings = set()                                     # who answers ICMP right now
    sl._icmp_alive = lambda ip, timeout_s=1.0: ip in pings
    sl.discover_govee = lambda **kw: list(reachable)
    sl.load_settings = lambda: {"bridge_prefixes": ["192.168.68."]}
    sl._diag_record = lambda *a, **k: None
    razer_sends = []
    eng.strips._send_razer = lambda ip, pt: razer_sends.append(ip)
    eng.STRIP_WATCH_S = 0.02                          # spin the loop fast
    try:
        t = sl.threading.Thread(target=sl.SceneEngine._strip_watchdog_loop, args=(eng,),
                                daemon=True)
        t.start()
        time.sleep(0.2)
        # First answer this run (2026-10-18): after a whole-rig power-on the one razer-ON sent
        # at attach can land while the strip is still booting, so the first answer arms it once.
        check("a strip's first answer this run arms it exactly once",
              sorted(eng.rearmed) == sorted([LOCAL, BRIDGE]), "%r" % (eng.rearmed,))
        eng.rearmed.clear()
        time.sleep(0.2)
        check("...then a healthy strip is left alone", eng.rearmed == [], "%r" % (eng.rearmed,))

        reachable.clear()                             # both strips unplugged
        time.sleep(0.2)
        check("...and an ABSENT strip is not re-armed either", eng.rearmed == [],
              "nothing to re-arm while it is still gone")

        reachable.update([LOCAL, BRIDGE])             # plugged back in
        time.sleep(0.2)
        check("a returning strip IS re-armed under workers", set(eng.rearmed) == {LOCAL, BRIDGE},
              "%r" % (sorted(set(eng.rearmed)),))

        # This loop must NEVER put a razer-ON on the wire by itself. Until 2026-09-16 it sent one
        # at every bridge strip every 10s to bound a silent streaming-mode exit; the strip now on
        # the bridge is an H61D3, which visibly re-inits on every redundant razer-ON, so the user
        # saw the rope blink dark on exactly that cadence. The protection moved to a manual
        # /strips/resync. The phases above ran healthy, absent and returning strips past this loop
        # many times over -- on the old code BRIDGE would be in here.
        check("the watchdog never sends a razer-ON on a timer", razer_sends == [],
              "%r -- a periodic razer-ON blinks the H61D3 rope" % (razer_sends,))
        # rearm() is the ONE thing it may still do, and only for a strip that actually went away
        # and came back (asserted above). Different mechanism: it pops _razer_t so the next frame
        # redoes activation, rather than blindly re-sending the bit at a strip that is fine.
        check("...and re-arms only on a real absence, never for being bridged",
              sorted(set(eng.rearmed)) == sorted([LOCAL, BRIDGE]),
              "both went absent and returned; %r" % (sorted(set(eng.rearmed)),))

        # Bryan's, 2026-09-26: a bridged strip that never left the venue wifi, whose probe
        # replies were lost (27-45% reply rate), was re-armed -- a visible blink -- 1,305 times
        # in 75 minutes. It still answered ping, so it never went anywhere.
        eng.rearmed.clear()
        pings.update([LOCAL, BRIDGE])
        reachable.clear()                             # replies lost, both still ping
        time.sleep(0.2)
        reachable.update([LOCAL, BRIDGE])
        time.sleep(0.2)
        check("a bridged strip that still pings is NOT re-armed after lost replies",
              BRIDGE not in eng.rearmed, "%r" % (sorted(set(eng.rearmed)),))
        # 2026-12-19: this used to say the opposite for a local strip. The Pi's own network lost
        # replies the same way (two strips re-armed every 2-4 min all day, both pinging fine).
        check("...and neither is a local strip that still pings",
              LOCAL not in eng.rearmed, "%r" % (sorted(set(eng.rearmed)),))
    finally:
        eng._strip_watch_stop.set()
        sl._icmp_alive = real_ping
        sl.discover_govee, sl.load_settings, sl._diag_record = (real_discover, real_settings,
                                                               real_diag)

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
