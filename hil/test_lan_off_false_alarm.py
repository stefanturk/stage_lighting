#!/usr/bin/env python3
"""A strip we are actively driving must never be reported as "LAN Control is off".

Reported from the rig 2026-09-21: "It says the single big strip is on wifi but lan control is
off. However it is actually working. It just turned back to normal."

It was a false alarm, and the logs say so precisely. In one 17-minute window all three strips
were filed as faulty seven times, every one of them tagged

    PINGS-BUT-SILENT (on the network, ignoring Govee probes -- LAN Control off in the Govee app?)

while the scene log shows scenes changing and running on those same strips throughout. Every one
of the seven outages lasted exactly 32.0 seconds -- one health-monitor tick. A fault whose
duration is always exactly one poll interval is a property of the poll, not of the device.

The mechanism: the health monitor and the strip watchdog send the SAME unicast discovery probe to
the SAME devices. The watchdog sends it every STRIP_WATCH_S (1.5s); the monitor every 30s. Probe
replies from the strips are lost heavily and in bursts (measured 2026-09-20: 12.4% mean, 75% max,
bursts of 50%, probe_ms median 28ms against a 1.0s timeout -- lost, not late). Two consecutive
monitor misses is an ordinary event; it was being turned into a named hardware diagnosis. Worse,
the diagnosis contradicts itself: per _icmp_alive, a light with LAN Control off "answers no Govee
probe ever again until it is re-enabled in the Govee app".

So the monitor now defers to the better-sampled loop, and the bar for reporting any light rose
from 2 sweeps to HEALTH_MISS_CONFIRM.

2026-09-21, second half: that stopped the false confirmations but not the false CLAIM. The moment
a fault was confirmed the UI named a cause for it, on a single sweep's evidence. Naming
"LAN Control is off" is a claim about a PERMANENT condition, so the only honest way to make it is
to wait: three states now, and the first one offers no advice at all.

    not_replying  confirmed missing, younger than LAN_OFF_CERTAIN_S.  grey, no cause named
    lan_off       on the network and silent for the whole window.     amber, names the fix
    off_network   not on the network, sustained.                      amber, power / Wi-Fi

Every one of the seven false alarms lasted 32.0s and would now live and die as not_replying.

Nothing here needs lights, a desk, or the router.

    python3 hil/test_lan_off_false_alarm.py
"""
import inspect
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class _Eng(object):
    """Just enough engine to run the real _strip_answering_now.

    sweep() below is a TRANSCRIPTION of the health monitor's confirm rule, not the rule itself --
    that rule lives in a closure inside a daemon thread and cannot be called directly. So the
    behavioural checks prove the rule is right, and the source pins at the end prove the shipping
    monitor is still running that rule. Mutating the monitor's call away is caught only by those
    pins; that is the known limit of this file. See [[tests-that-stub-the-method-with-the-bug]]."""
    _strip_answering_now = sl.SceneEngine._strip_answering_now
    STRIP_PROBE_TRUST_S = sl.SceneEngine.STRIP_PROBE_TRUST_S
    HEALTH_MISS_CONFIRM = sl.SceneEngine.HEALTH_MISS_CONFIRM
    STRIP_WATCH_S = sl.SceneEngine.STRIP_WATCH_S
    LAN_OFF_CERTAIN_S = sl.SceneEngine.LAN_OFF_CERTAIN_S

    def __init__(self):
        self._strip_probe_ok_t = {}
        self._miss_counts = {}
        self._fault_since = {}
        self.light_map = [STRIP, BULB]

    def classify(self, confirmed, on_net, now_m):
        """The health monitor's three-state rule, as written. Same transcription caveat as
        sweep() — the shipping copy lives in a closure; the source pins guard it."""
        for i in list(self._fault_since):
            if i not in confirmed:
                del self._fault_since[i]
        out = {}
        for i in sorted(confirmed):
            age = now_m - self._fault_since.setdefault(i, now_m)
            if age < self.LAN_OFF_CERTAIN_S:
                out[i] = "not_replying"
            else:
                out[i] = "lan_off" if on_net.get(i) else "off_network"
        return out

    def sweep(self, found_set):
        """The health monitor's confirm rule, as written."""
        confirmed = set()
        for i, ip in enumerate(self.light_map):
            if ip is None:
                continue
            if ip in found_set or self._strip_answering_now(ip):
                self._miss_counts[ip] = 0
            else:
                self._miss_counts[ip] = self._miss_counts.get(ip, 0) + 1
            if self._miss_counts[ip] >= self.HEALTH_MISS_CONFIRM:
                confirmed.add(i)
        return confirmed


STRIP = "192.168.8.232"      # the 45-segment H618F — "the single big strip"
BULB = "192.168.8.211"


def main():
    print("the watchdog's answer outranks the monitor's silence")
    eng = _Eng()
    eng._strip_probe_ok_t[STRIP] = time.monotonic()          # watchdog just heard from it
    # The exact reported scenario: the monitor misses the strip on sweep after sweep while the
    # watchdog keeps hearing it. Six sweeps is three minutes.
    confirmed = set()
    for _ in range(6):
        eng._strip_probe_ok_t[STRIP] = time.monotonic()      # a live strip, answering all along
        confirmed |= eng.sweep(set())
    # Index 0 is the strip, index 1 the bulb. The bulb SHOULD be confirmed here -- nothing is
    # answering for it -- so this asserts about the strip alone, not about the sweep being empty.
    check("a strip answering the watchdog is never filed as faulty", 0 not in confirmed,
          "confirmed %s over 6 sweeps (3 minutes); the bulb is meant to be in there"
          % sorted(confirmed))
    check("...and its miss counter is not left armed", eng._miss_counts[STRIP] == 0,
          "count %d" % eng._miss_counts[STRIP])

    print("a strip that has genuinely gone quiet is still caught")
    eng = _Eng()
    eng._strip_probe_ok_t[STRIP] = time.monotonic() - (eng.STRIP_PROBE_TRUST_S + 1.0)
    got = [sorted(eng.sweep(set())) for _ in range(4)]
    check("silent on the watchdog too, so it is reported", 0 in got[-1],
          "confirmed per sweep: %s" % got)
    check("...and only after %d sweeps, not 2" % eng.HEALTH_MISS_CONFIRM,
          0 not in got[eng.HEALTH_MISS_CONFIRM - 2] and 0 in got[eng.HEALTH_MISS_CONFIRM - 1],
          "the old bar was 2 sweeps / ~60s, which this network produces routinely")
    check("a stale stamp is not trusted",
          not sl.SceneEngine._strip_answering_now(eng, STRIP),
          "%.0fs old against a %.0fs window"
          % (eng.STRIP_PROBE_TRUST_S + 1.0, eng.STRIP_PROBE_TRUST_S))

    print("a bulb has no watchdog, so nothing changed for it but the bar")
    eng = _Eng()
    got = [sorted(eng.sweep(set())) for _ in range(3)]
    check("a bulb with no stamp is still reported", 1 in got[-1],
          "confirmed per sweep: %s" % got)
    check("never-probed devices are not silently trusted",
          not sl.SceneEngine._strip_answering_now(eng, "10.0.0.1"),
          "no stamp means no opinion, not 'alive'")

    print("a young fault says only that the light is not replying")
    eng = _Eng()
    t0 = 1000.0
    # The exact false alarm: confirmed, still pinging, and 32 seconds old.
    st = eng.classify({0}, {0: True}, t0)
    check("the moment it is confirmed, no cause is named", st[0] == "not_replying",
          "state %r at 0s" % st[0])
    st = eng.classify({0}, {0: True}, t0 + 32.0)
    check("still no cause at 32s — the length of all seven false alarms",
          st[0] == "not_replying", "state %r" % st[0])
    st = eng.classify({0}, {0: True}, t0 + eng.LAN_OFF_CERTAIN_S - 0.1)
    check("nor one tick short of the bar", st[0] == "not_replying",
          "state %r at %.1fs" % (st[0], eng.LAN_OFF_CERTAIN_S - 0.1))

    print("a fault that OUTLASTS the bar earns its diagnosis")
    st = eng.classify({0}, {0: True}, t0 + eng.LAN_OFF_CERTAIN_S)
    check("on the network and silent all that time ⇒ LAN Control", st[0] == "lan_off",
          "state %r at %.0fs" % (st[0], eng.LAN_OFF_CERTAIN_S))
    eng2 = _Eng()
    check("not on the network ⇒ off Wi-Fi, not a Govee setting",
          eng2.classify({1}, {1: False}, t0)[1] == "not_replying"
          and eng2.classify({1}, {1: False}, t0 + eng2.LAN_OFF_CERTAIN_S)[1] == "off_network",
          "quiet first, then off_network")

    print("recovery resets the clock — a later fault is judged on its OWN age")
    eng = _Eng()
    eng.classify({0}, {0: True}, t0)                      # fault starts
    eng.classify(set(), {}, t0 + 200.0)                   # recovers at 200s
    check("the start time is dropped on recovery", 0 not in eng._fault_since,
          "left %s" % sorted(eng._fault_since))
    st = eng.classify({0}, {0: True}, t0 + 260.0)         # 260s later it faults again
    check("a fresh fault is young again, not inheriting 200s", st[0] == "not_replying",
          "state %r — without the reset this would already read lan_off" % st[0])

    print("the certainty bar, pinned to a number and not to itself")
    # Same trap as HEALTH_MISS_CONFIRM below: _Eng reads the constant off the class, so every
    # check above moves WITH it and none would notice it being cut to 30s.
    check("a cause is not named until the fault has lasted 5 minutes",
          sl.SceneEngine.LAN_OFF_CERTAIN_S >= 300.0,
          "= %.0fs (the false alarms were 32.0s; ten 30s sweeps is the bar)"
          % sl.SceneEngine.LAN_OFF_CERTAIN_S)

    print("the bar itself, pinned to a number and not to itself")
    # _Eng reads HEALTH_MISS_CONFIRM off the class, so every check above moves WITH the constant
    # and none of them notices it being lowered -- verified by mutating it to 2, which the whole
    # file passed. This is the check that catches that.
    check("a light must miss at least 3 sweeps before it is reported",
          sl.SceneEngine.HEALTH_MISS_CONFIRM >= 3,
          "= %d (2 means ~60s of silence, which this network produces routinely)"
          % sl.SceneEngine.HEALTH_MISS_CONFIRM)

    print("the trust window is wide enough to cover a burst of lost probes")
    rounds = sl.SceneEngine.STRIP_PROBE_TRUST_S / sl.SceneEngine.STRIP_WATCH_S
    check("it spans several watchdog rounds", rounds >= 4,
          "%.0fs / %.1fs = %.1f rounds" % (sl.SceneEngine.STRIP_PROBE_TRUST_S,
                                           sl.SceneEngine.STRIP_WATCH_S, rounds))
    check("but is shorter than one monitor sweep, so it cannot mask a real death",
          sl.SceneEngine.STRIP_PROBE_TRUST_S < 30.0,
          "%.0fs against a 30s sweep" % sl.SceneEngine.STRIP_PROBE_TRUST_S)

    print("both loops are actually wired to it")
    wsrc = inspect.getsource(sl.SceneEngine._strip_watchdog_loop)
    check("the watchdog stamps a strip that answers",
          "self._strip_probe_ok_t[ip] = time.monotonic()" in wsrc)
    msrc = inspect.getsource(sl.SceneEngine.start_health_monitor)
    check("the monitor consults it before counting a miss",
          "self._strip_answering_now(ip)" in msrc)
    check("the monitor's bar is the named constant, not a literal 2",
          "self.HEALTH_MISS_CONFIRM" in msrc and ">= 2" not in msrc)
    check("the monitor classifies by duration, not on the first confirmed sweep",
          "age < self.LAN_OFF_CERTAIN_S" in msrc and "self._fault_since" in msrc,
          "the age COMPARISON, not just a mention of the constant")
    check("it publishes all three states", msrc.count('"not_replying"') == 1
          and msrc.count('"lan_off"') >= 1 and msrc.count('"off_network"') >= 1)
    check("lan_off and dropped stay DERIVED from faults, not computed twice",
          'if state == "lan_off"' in msrc and 'elif state == "off_network"' in msrc)
    check("the fault clock is cleared on recovery",
          "del self._fault_since[i]" in msrc)

    print("and a DROP line no longer claims we stopped sending to a strip")
    tsrc = inspect.getsource(sl._diag_bulb_trend)
    check("worker-driven addresses print tx/s ? instead of a confident 0.0",
          '"?" if worker_driven else' in tsrc)
    check("the monitor passes that flag on every trend line it prints",
          msrc.count("worker_driven=self._worker_driven(ip)") == msrc.count("_diag_bulb_trend("),
          "%d of %d call sites" % (msrc.count("worker_driven=self._worker_driven(ip)"),
                                   msrc.count("_diag_bulb_trend(")))

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
