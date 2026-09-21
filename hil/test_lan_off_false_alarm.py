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
import threading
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

    def classify(self, confirmed, on_net, now_m, burst_silent=None, burst_asked=True):
        """The health monitor's three-state rule, as written. Same transcription caveat as
        sweep() — the shipping copy lives in a closure; the source pins guard it.

        burst_silent defaults to "everyone stayed silent", which is what the duration tests
        below assume; pass a smaller set to model a light that answered the burst."""
        for i in list(self._fault_since):
            if i not in confirmed:
                del self._fault_since[i]
        if burst_silent is None:
            burst_silent = {self.light_map[i] for i in confirmed}
        out = {}
        for i in sorted(confirmed):
            ip = self.light_map[i]
            if burst_asked and ip not in burst_silent:
                self._miss_counts[ip] = 0
                self._fault_since.pop(i, None)
                continue                       # disproved by the burst — not a fault at all
            age = now_m - self._fault_since.setdefault(i, now_m)
            if age < self.LAN_OFF_CERTAIN_S or not burst_asked:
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

    print("the burst is what proves it, and the bar is only a floor")
    # A light that answers the burst is not faulted at all, however long it has been missing.
    eng3 = _Eng()
    eng3.classify({1}, {1: True}, t0)
    st = eng3.classify({1}, {1: True}, t0 + 10 * eng3.LAN_OFF_CERTAIN_S,
                       burst_silent=set())          # it replied
    check("a light that answers the burst is cleared, not named",
          st == {}, "states %r after 10x the bar" % st)
    check("and its clock is reset, so a later fault is judged on its own age",
          1 not in eng3._fault_since)
    # No burst on the wire (discovery lock busy) must claim nothing, at any age.
    eng4 = _Eng()
    eng4.classify({1}, {1: True}, t0)
    st = eng4.classify({1}, {1: True}, t0 + 10 * eng4.LAN_OFF_CERTAIN_S, burst_asked=False)
    check("a burst we never sent names no cause",
          st[1] == "not_replying", "state %r" % st[1])
    # Both together: silent burst AND past the floor AND on the network.
    eng5 = _Eng()
    eng5.classify({1}, {1: True}, t0)
    st = eng5.classify({1}, {1: True}, t0 + eng5.LAN_OFF_CERTAIN_S)
    check("silent burst + past the floor + on the network = lan_off",
          st[1] == "lan_off", "state %r" % st[1])

    print("the floor, pinned to a number and not to itself")
    # Same trap as HEALTH_MISS_CONFIRM below: _Eng reads the constant off the class, so every
    # check above moves WITH it and none would notice it being cut to zero.
    # 300s was the old bar, when duration WAS the evidence. The burst is the evidence now, so
    # the floor only has to outlast the measured false-alarm class (32.0s) and give a
    # rebooting bulb time to bring its Govee listener up.
    check("the floor still outlasts the false alarms that caused all this",
          sl.SceneEngine.LAN_OFF_CERTAIN_S >= 40.0,
          "= %.0fs (the false alarms were 32.0s)" % sl.SceneEngine.LAN_OFF_CERTAIN_S)
    check("and a burst is five probes, the number the rig measurement justifies",
          sl.LAN_OFF_BURST_ROUNDS >= 5, "= %d" % sl.LAN_OFF_BURST_ROUNDS)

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
    # M1 (2026-09-21) proved this file's known weakness: neutering the shipping monitor's
    # disproving branch left every _Eng-based check green, because _Eng is a transcription.
    # Only a source pin on the branch ITSELF catches that.
    check("the shipping monitor really does clear a fault the burst disproved",
          "if burst_asked and ip not in burst_silent:" in msrc
          and "disproved.add(i)" in msrc and "confirmed -= disproved" in msrc,
          "the branch itself, not just a mention of burst_silent")
    check("the monitor requires BOTH the floor and a burst it actually sent",
          "age < self.LAN_OFF_CERTAIN_S or not burst_asked" in msrc
          and "_govee_probe_burst(" in msrc and "self._fault_since" in msrc,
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

    print("the burst prober itself")
    # Nothing is listening on 127.0.0.1:4001, so a burst there must come back fully silent.
    # If the port or the discovery lock is busy (a local sim, a parallel test) the call is
    # entitled to say "never asked" — but it may NEVER say "asked and heard nothing".
    silent, asked = sl._govee_probe_burst(["127.0.0.1"], rounds=2, wait_s=0.05)
    check("an empty list is answered without probing anything",
          sl._govee_probe_burst([]) == (set(), True))
    check("an address with nothing behind it reads silent",
          (silent == {"127.0.0.1"}) if asked else silent == set(),
          "asked=%s silent=%r" % (asked, silent))

    # The contract that keeps it off the strip watchdog's back: one burst covers every faulted
    # address at once, so its cost is set by `rounds`, never by how many lights are broken.
    t0_1 = time.time()
    sl._govee_probe_burst(["127.0.0.1"], rounds=3, wait_s=0.05)
    one = time.time() - t0_1
    t0_n = time.time()
    sl._govee_probe_burst(["127.0.0.%d" % (2 + i) for i in range(24)], rounds=3, wait_s=0.05)
    many = time.time() - t0_n
    check("24 faulted lights cost about the same as 1",
          many < one + 0.35, "1 ip %.3fs vs 24 ips %.3fs" % (one, many))

    print("a proven-deaf bulb stops being streamed at")
    drv = sl.GoveeDriver.__new__(sl.GoveeDriver)
    drv._ips, drv._lock = ["10.99.0.1"], threading.Lock()
    drv._last, drv._last_t, drv._last_true, drv._resting = {}, {}, {}, {}
    drv.pulse_blend, drv.pulse_cap = 1.0, 5.0
    drv.min_send_s = sl.GoveeDriver.MIN_SEND_S
    drv.strip_ips = frozenset()
    sent = []
    drv._sock = None
    real_safe = sl._sendto_safe
    sl._sendto_safe = lambda sock, pkt, ip, port, kind: (sent.append((ip, time.monotonic())), True)[1]
    try:
        drv.quiet_ips = frozenset()
        with drv._lock:
            drv._send_ip("10.99.0.1", 9, 9, 9, True, force=True)
        check("a normal bulb is sent to", len(sent) == 1, "%d packets" % len(sent))
        drv.quiet_ips = frozenset(["10.99.0.1"])
        before = len(sent)
        with drv._lock:
            for v in range(20, 40):
                drv._send_ip("10.99.0.1", v, v, v, True, force=True)
        check("once proven deaf, 20 forced colour changes send nothing",
              len(sent) == before, "%d extra packets" % (len(sent) - before))
        # ...but it must still be repainted soon after it comes back, without waiting for a sweep.
        drv._last_t["10.99.0.1"] = time.monotonic() - (sl.GoveeDriver.QUIET_RETRY_S + 0.01)
        with drv._lock:
            drv._send_ip("10.99.0.1", 50, 50, 50, True, force=True)
        check("but the trickle still gets through, so a recovery is repainted",
              len(sent) == before + 1, "%d extra packets" % (len(sent) - before))
    finally:
        sl._sendto_safe = real_safe
    check("the trickle is slow enough to matter but fast enough to heal",
          2.0 <= sl.GoveeDriver.QUIET_RETRY_S <= 10.0,
          "%.1fs vs the ~0.1s scene rate it replaces" % sl.GoveeDriver.QUIET_RETRY_S)

    msrc2 = inspect.getsource(sl.SceneEngine.start_health_monitor)
    check("only PROVEN faults are quieted — never the unproven not_replying",
          'f["state"] in ("lan_off", "off_network")' in msrc2
          and "self.real.quiet_ips = frozenset(" in msrc2)
    dsrc = inspect.getsource(sl.GoveeDriver._send_ip)
    check("and the driver applies it ahead of the force bypass",
          dsrc.index("self.quiet_ips") < dsrc.index("if not force:"))

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
