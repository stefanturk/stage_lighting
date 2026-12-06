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

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_lan_off_false_alarm.py
"""
import inspect
import os
import sys
import socket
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
          "now_ok = time.monotonic()" in wsrc and "self._strip_probe_ok_t[ip] = now_ok" in wsrc)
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

    # A slow bridged light answers after the burst's own windows have closed (0.5-2.5s at
    # Bryan's, 2026-09-25). The tail must hear it; without the tail it would read deaf.
    def late_reply(delay):
        def run():
            time.sleep(delay)
            u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            u.sendto(b'{"msg":{"cmd":"scan"}}', ("127.0.0.1", 4002))
            u.close()
        threading.Thread(target=run, daemon=True).start()
    late_reply(0.5)
    s_tail, a_tail = sl._govee_probe_burst(["127.0.0.1"], rounds=1, wait_s=0.05, tail_s=1.5)
    late_reply(0.5)
    s_none, a_none = sl._govee_probe_burst(["127.0.0.1"], rounds=1, wait_s=0.05, tail_s=0.0)
    time.sleep(0.6)
    check("the bridge tail hears a reply that lands after the burst",
          (not a_tail) or s_tail == set(), "silent=%r" % (s_tail,))
    check("without the tail the same late reply is missed",
          (not a_none) or s_none == {"127.0.0.1"}, "silent=%r" % (s_none,))
    check("the tail is on by default only for bridged addresses",
          "BRIDGE_REPLY_TAIL_S if _count_bridged(ips) else 0.0"
          in inspect.getsource(sl._govee_probe_burst))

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
          'f["state"] == "off_network"' in msrc2 and 'f["state"] == "lan_off"' in msrc2
          and "not_replying" not in msrc2.split("self.real.quiet_ips = frozenset(")[1][:400]
          and "self.real.quiet_ips = frozenset(" in msrc2)
    check("a bridged lan_off light keeps getting the show (its 'deaf' proof is unreliable)",
          '_device_net(f["ip"], _bp) == "local"' in msrc2)
    dsrc = inspect.getsource(sl.GoveeDriver._send_ip)
    check("and the driver applies it ahead of the force bypass",
          dsrc.index("self.quiet_ips") < dsrc.index("if not force:"))

    print("a bulb that has not answered yet is not streamed at (the unheard-gate)")
    # The startup counterpart of quiet_ips: that one is "we proved it stopped listening", this
    # one is "it has never yet proved it is there". Off by default on the class, so every driver
    # built by calibration, the simulator or a test is ungated by construction.
    check("a fresh driver is ungated — the gate can never be the default",
          sl.GoveeDriver.unheard_gate is False and not sl.GoveeDriver.heard_ips)
    drv2 = sl.GoveeDriver.__new__(sl.GoveeDriver)
    drv2._ips, drv2._lock = ["10.99.0.7"], threading.Lock()
    drv2._last, drv2._last_t, drv2._last_true, drv2._resting = {}, {}, {}, {}
    drv2.pulse_blend, drv2.pulse_cap = 1.0, 5.0
    drv2.min_send_s = sl.GoveeDriver.MIN_SEND_S
    drv2.strip_ips, drv2.quiet_ips, drv2._sock = frozenset(), frozenset(), None
    sent2 = []
    real_safe2 = sl._sendto_safe
    sl._sendto_safe = lambda sock, pkt, ip, port, kind: (sent2.append(ip), True)[1]
    try:
        drv2.unheard_gate, drv2.heard_ips = True, frozenset()
        with drv2._lock:
            for v in range(10, 40):
                drv2._send_ip("10.99.0.7", v, v, v, True, force=True)
        check("gated and never heard from: 30 forced writes send NOTHING",
              sent2 == [], "%d packets" % len(sent2))
        drv2.heard_ips = frozenset(["10.99.0.7"])
        with drv2._lock:
            drv2._send_ip("10.99.0.7", 77, 77, 77, True, force=True)
        check("one reply is enough — it is streamed the moment it checks in",
              len(sent2) == 1, "%d packets" % len(sent2))
    finally:
        sl._sendto_safe = real_safe2
    dsrc2 = inspect.getsource(sl.GoveeDriver._send_ip)
    check("the gate is ahead of the force bypass, like the quiet guard",
          dsrc2.index("self.unheard_gate") < dsrc2.index("if not force:"))

    print("...and the gate ALWAYS lifts — a dark stage beats any packet we might save")
    # The dangerous failure here is not a missed packet, it is a gate that sticks. So this drives
    # the REAL start_health_monitor rather than a transcription of it (the M1 lesson below), with
    # the prober stubbed, and watches what actually happens to the flag.
    def _engine(hear, max_s=90.0):
        """A bare SceneEngine wired to a bare driver. `hear` becomes _govee_probe_burst."""
        e = sl.SceneEngine.__new__(sl.SceneEngine)
        e._health_started, e._simulated, e._sim_devices = False, False, False
        e.light_map = ["10.99.0.7", "10.99.0.8"]
        d = sl.GoveeDriver.__new__(sl.GoveeDriver)
        d.strip_ips, d.quiet_ips = frozenset(), frozenset()
        e.real = d
        e.HEARD_GATE_MAX_S = max_s
        return e

    def _wait_ungated(e, limit):
        t0 = time.time()
        while time.time() - t0 < limit:
            if not e.real.unheard_gate:
                return time.time() - t0
            time.sleep(0.02)
        return None

    real_burst, real_rec = sl._govee_probe_burst, sl._diag_record
    gate_lines = []
    sl._diag_record = lambda kind, msg="", *a, **k: (
        gate_lines.append(msg) if kind == "HEARDGATE" else None)

    def _last_gate_line():
        return gate_lines[-1] if gate_lines else ""
    try:
        sl._govee_probe_burst = lambda ips, rounds=5, wait_s=0.3: (set(), True)
        e = _engine(None)
        e.start_health_monitor()
        check("the gate is armed synchronously, before any thread can send",
              e.real.unheard_gate is True)
        took = _wait_ungated(e, 6.0)
        check("everyone answers -> it lifts in a second or two, not in HEARD_GATE_MAX_S",
              took is not None and took < 3.0, "lifted after %s" % (
                  "%.2fs" % took if took is not None else "NEVER"))
        check("and the bulbs that answered are the ones now being streamed",
              set(e.real.heard_ips) == {"10.99.0.7", "10.99.0.8"},
              "heard=%r" % (sorted(e.real.heard_ips),))
        # The log has to say WHY it lifted. An early lift and a ceiling lift both print the
        # same counts, so without the reason the two are indistinguishable after the fact --
        # which is exactly the ambiguity that made the 2026-09-21 slow-boot question hard.
        check("the log line names the early lift, not just the counts",
              "all answered" in _last_gate_line(), _last_gate_line())
        check("and it says how long the gate was up",
              "lifted after" in _last_gate_line(), _last_gate_line())

        # Nobody ever answers: the gate must still come down, on the ceiling alone.
        sl._govee_probe_burst = lambda ips, rounds=5, wait_s=0.3: (set(ips), True)
        e2 = _engine(None, max_s=1.0)
        e2.start_health_monitor()
        took2 = _wait_ungated(e2, 8.0)
        check("nobody answers -> HEARD_GATE_MAX_S lifts it anyway; the stage is never held dark",
              took2 is not None, "lifted after %s" % (
                  "%.2fs" % took2 if took2 is not None else "NEVER"))
        check("and it then streams to the ones it never heard, rather than abandoning them",
              not e2.real.heard_ips, "heard=%r" % (sorted(e2.real.heard_ips),))
        check("a ceiling lift is logged as a ceiling lift, never as everyone answering",
              "ceiling" in _last_gate_line() and "all answered" not in _last_gate_line(),
              _last_gate_line())

        # The prober itself blows up: the `finally` is the only thing standing between that and
        # a permanently dark rig, so it is worth a test of its own.
        def _boom(ips, rounds=5, wait_s=0.3):
            raise RuntimeError("port 4002 is taken")
        sl._govee_probe_burst = _boom
        # The prober thread is SUPPOSED to let that escape and be logged — a silently swallowed
        # probe failure is worse than a noisy one. Muffle it here only: the traceback goes to
        # stderr from a daemon thread, and racing the interpreter's own shutdown for that
        # stream aborts the process with exit 134 on a run where every check passed.
        real_hook = threading.excepthook
        threading.excepthook = lambda args: None
        e3 = _engine(None)
        e3.start_health_monitor()
        took3 = _wait_ungated(e3, 6.0)
        check("the prober raising still lifts the gate (the finally:, not the ceiling)",
              took3 is not None and took3 < 3.0, "lifted after %s" % (
                  "%.2fs" % took3 if took3 is not None else "NEVER"))
        check("and a crashed prober is named as one, not passed off as a normal lift",
              "prober failed" in _last_gate_line()
              and "port 4002 is taken" in _last_gate_line(), _last_gate_line())
        threading.excepthook = real_hook
    finally:
        sl._govee_probe_burst, sl._diag_record = real_burst, real_rec

    check("the ceiling is bounded and short enough to survive a bad probe path",
          10.0 <= sl.SceneEngine.HEARD_GATE_MAX_S <= 180.0,
          "= %.0fs" % sl.SceneEngine.HEARD_GATE_MAX_S)

    msrc3 = inspect.getsource(sl.SceneEngine.start_health_monitor)
    # Source pins for the parts no stub can reach — same reasoning as the M1 pins below.
    check("the simulator is never gated (the fake stage has nothing to answer a probe)",
          "self._simulated or self._sim_devices" in msrc3 and "if gated:" in msrc3)
    check("presence is proved by ONE reply, not a burst — absence is what needs five",
          "rounds=1" in msrc3)
    check("the lift is in a finally:, so no exception can strand the gate",
          "finally:" in msrc3 and "self.real.unheard_gate = False" in msrc3)
    check("and the 30s sweep feeds it too, so a late joiner is un-gated without the prober",
          "self.real.heard_ips = frozenset(self.real.heard_ips | found_set)" in msrc3)

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
