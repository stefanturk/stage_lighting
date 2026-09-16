#!/usr/bin/env python3
"""The radio instruments count the air, and cost nothing when nothing is wrong.

Why this exists. Everything the Health panel measured until now described the BOX — frame cost,
loop rate, CPU. The rig is going from ~12 ropes to 30+ on one shared 2.4GHz channel, and the
obvious next build is an airtime governor: something that pushes the send rate down when the
channel is full. A governor built without numbers throttles a perfectly good show on a hunch, so
the numbers come first. Two of them:

  tx_blocked_pps   colour changes the per-bulb rate cap swallowed — the DEMAND side of airtime
  probe_ms/miss    round-trip of the targeted unicast probe — the SUPPLY side. Two loops issue
                   it (the strip watchdog every 1.5s, the health monitor every 30s), against
                   different populations, which is why probe_n ships beside miss_pct.

What this file pins is mostly what must NOT happen. An instrument that miscounts is worse than
no instrument, because a governor would then act on it: over-count and it throttles a healthy
show, under-count and it never fires. And a probe reading that is stale must never be readable
as healthy — the held-value design is the part most likely to be "simplified" into the latched
telemetry bug this codebase has already shipped twice (see _refresh_last_exit, the "restarts
214" crash-log scan).

    python3 hil/test_radio_instrument.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


class _Sock(object):
    """Stands in for the driver's UDP socket. Counts real sends so the test can tell a packet
    that went out from one the rate cap swallowed — the whole distinction being measured."""
    def __init__(self):
        self.sent = 0
    def sendto(self, pkt, addr):
        self.sent += 1


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    def blocked_since(fn):
        """Run fn and return (packets actually sent, sends the rate cap blocked)."""
        sl._RADIO["tx_blocked"] = 0
        before = drv._sock.sent
        fn()
        return drv._sock.sent - before, sl._RADIO["tx_blocked"]

    drv = sl.GoveeDriver(["10.0.0.1", "10.0.0.2"])
    drv._sock = _Sock()
    # Stamp both bulbs as last sent to a second ago, rather than relying on the empty-dict
    # default. _send_ip reads `now - _last_t.get(ip, 0.0)`, and time.monotonic() is only a few
    # HUNDREDTHS of a second into a freshly started interpreter — so for the first ~50ms of any
    # process that default reads as "just sent" and the cap swallows the send. Live that is
    # invisible (nothing renders in the first 50ms of boot), but a test that starts fast enough
    # would measure it instead of what it came to measure, and did: this file passed on a slow
    # first run and failed on every run after.
    for _ip in ("10.0.0.1", "10.0.0.2"):
        drv._last_t[_ip] = time.monotonic() - 1.0

    print("a blocked send is a colour change the wire refused, and nothing else")
    sent, blocked = blocked_since(lambda: drv.set_light(0, 255, 0, 0))
    check("the first colour goes out and blocks nothing", (sent, blocked) == (1, 0),
          "sent %d, blocked %d" % (sent, blocked))
    # Immediately after, inside min_send_s (50ms): a DIFFERENT colour is what the cap exists to
    # swallow, and is exactly what the show is losing when the air gets busy.
    sent, blocked = blocked_since(lambda: drv.set_light(0, 0, 255, 0))
    check("a colour change inside the rate cap is counted", (sent, blocked) == (0, 1),
          "sent %d, blocked %d" % (sent, blocked))
    # The SAME colour again is the keepalive path, not the rate cap. Counting it would make the
    # number read high on a perfectly idle stage — the scenes repaint constantly — and a
    # governor reading that would throttle a rig that was asking for nothing at all.
    drv._last["10.0.0.1"] = (0, 255, 0)     # pretend the blocked change had landed
    sent, blocked = blocked_since(lambda: drv.set_light(0, 0, 255, 0))
    check("a redundant repaint is NOT a blocked send", (sent, blocked) == (0, 0),
          "dedupe and the rate cap are different things")
    # A forced send bypasses the cap entirely, so there is nothing to block.
    sent, blocked = blocked_since(lambda: drv.set_light(0, 9, 9, 9, force=True))
    check("a forced send is never counted as blocked", (sent, blocked) == (1, 0),
          "sent %d, blocked %d" % (sent, blocked))
    # A strip is refused before the cap is ever consulted (a colorwc knocks it out of streaming
    # — see strip_ips). That refusal is not airtime pressure and must not read as any.
    drv.strip_ips = frozenset(["10.0.0.2"])
    sent, blocked = blocked_since(lambda: drv.set_light(1, 1, 2, 3))
    check("a strip refusal is not a blocked send", (sent, blocked) == (0, 0),
          "it never wanted the airtime in the first place")
    drv.strip_ips = frozenset()

    # Past the cap, the same change goes out. Proves the counter tracks a REAL constraint and
    # not merely "this call did nothing".
    time.sleep(sl.GoveeDriver.MIN_SEND_S * 1.5)
    sent, blocked = blocked_since(lambda: drv.set_light(0, 7, 7, 7))
    check("once the cap expires the change lands", (sent, blocked) == (1, 0),
          "sent %d, blocked %d" % (sent, blocked))

    print("the probe reading is arithmetic on real round-trips")
    t0 = time.monotonic()
    sl._probe_record(["a", "b", "c", "d"],
                     [("a", t0 + 0.010), ("b", t0 + 0.030), ("c", t0 + 0.110)], t0)
    p = sl._PROBE
    check("mean is the mean of the replies", abs(p["mean_ms"] - 50.0) < 1.0,
          "10+30+110 over 3 -> %.1fms" % p["mean_ms"])
    check("max is the slowest single reply", abs(p["max_ms"] - 110.0) < 1.0,
          "%.1fms" % p["max_ms"])
    check("miss is what never answered", abs(p["miss_pct"] - 25.0) < 0.01,
          "1 of 4 -> %.0f%%" % p["miss_pct"])
    check("...and it records how many it asked", p["n"] == 4, "n=%d" % p["n"])

    sl._probe_record(["a", "b"], [], t0)
    check("a probe nobody answers reads 100%% missed, not 0", sl._PROBE["miss_pct"] == 100.0,
          "silence is the loudest reading this has")
    check("...and its latency is 0, not a stale 110ms", sl._PROBE["max_ms"] == 0.0,
          "carrying the last probe's latency through a total blackout would read as healthy")

    print("a stale reading can never be mistaken for a fresh one")
    # The held-value design: the monitor probes every 30s against a 1Hz ring, so the series
    # holds between probes on purpose. The guard that makes that honest is probe_age_s.
    prev = dict(sl._PROBE)
    sl._probe_record([], [], t0)
    check("an empty probe leaves the last real answer alone", sl._PROBE == prev,
          "the monitor stands down while mapping and in --sim; that is not new data")
    aged = time.monotonic() - sl._PROBE["at"]
    check("...and the age keeps climbing while it does", aged >= 0.0,
          "probe_age_s is published beside the value for exactly this reason")

    print("the series are wired into the ring the same way as everything else")
    for name in ("tx_blocked_pps", "probe_ms", "probe_ms_max", "probe_miss_pct", "probe_age_s",
                 "probe_n"):
        check("%s is a published series" % name, name in sl.TM_SERIES)
    check("the worst round-trip survives decimation", "probe_ms_max" in sl.TM_SERIES_MAX,
          "averaging it across a bucket erases the one slow reply that matters")
    check("...but the mean does not pretend to be a spike detector",
          "probe_ms" not in sl.TM_SERIES_MAX)
    # The ring allocates one array per name and add_sample writes every one of them, so a
    # series declared but never fed (or fed but never declared) is a silent hole.
    ring = sl._SessionMetrics(window_s=60, sample_s=1.0)
    check("the ring carries them", all(n in ring._buf for n in
                                       ("tx_blocked_pps", "probe_ms", "probe_age_s")))

    print("an instrument must not be able to break the show")
    # _probe_record runs inside discover_govee, on the health monitor's thread, 30s after boot
    # forever. Nothing it is handed is validated upstream.
    for bad in ([None], "not-a-list"):
        try:
            sl._probe_record(bad, [], time.monotonic())
            ok = True
        except Exception as e:
            ok = False
            detail = repr(e)
        check("garbage in does not raise: %r" % (bad,), ok, "" if ok else detail)

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
