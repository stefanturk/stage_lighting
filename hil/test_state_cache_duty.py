#!/usr/bin/env python3
"""/state must never starve the lights, however big the rig gets.

The UI polls at ~30Hz and the server caches, so the CACHE RATE is the rebuild rate. That made a
fixed cache interval a hidden coupling between rig size and lighting smoothness: the interval was
set to 10Hz when a rebuild cost 30-80ms, then the rig grew to four 15-segment strips plus ten
bulbs and a rebuild measured 96ms median on the router. 10Hz x 96ms is ~1000ms of work per
second — /state alone would eat a whole core whenever the iPad was open, taken straight from the
scene and flush loops. Nothing was broken; the rig simply outgrew a constant.

So the interval is now derived from what a rebuild actually costs, and this pins the property
that matters (bounded duty cycle) rather than any particular number.

    python3 hil/test_state_cache_duty.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-52s %s" % ("ok" if ok else "FAIL", name, detail))

    f = sl._state_cache_interval
    duty = lambda ms: (ms / 1000.0) / f(ms / 1000.0) * 100.0     # noqa: E731

    print("the floor: a cheap rig is not slowed down")
    check("a 5ms rebuild still polls at the floor rate",
          f(0.005) == sl.STATE_CACHE_S, "%.0f ms" % (f(0.005) * 1000))
    check("a 20ms rebuild still polls at the floor rate",
          f(0.020) == sl.STATE_CACHE_S, "%.0f ms" % (f(0.020) * 1000))

    print("the duty cap: a big rig backs itself off")
    for ms in (50, 96, 150, 200):
        check("a %dms rebuild is capped near %.0f%% of a core" % (ms, 100.0 / sl.STATE_CACHE_DUTY),
              abs(duty(ms) - 100.0 / sl.STATE_CACHE_DUTY) < 0.01,
              "every %.0f ms (%.1f Hz), duty %.1f%%" % (f(ms / 1000.0) * 1000,
                                                       1.0 / f(ms / 1000.0), duty(ms)))

    print("the ceiling: the UI never stops feeling connected")
    check("even a 2s rebuild polls at least once a second",
          f(2.0) == sl.STATE_CACHE_MAX_S, "%.0f ms" % (f(2.0) * 1000))
    check("the ceiling is 1Hz or faster", sl.STATE_CACHE_MAX_S <= 1.0)

    print("monotonic and sane everywhere")
    prev = 0.0
    mono = True
    for ms in range(0, 2000, 7):
        v = f(ms / 1000.0)
        if v < prev - 1e-9:
            mono = False
        prev = v
    check("a costlier rebuild never polls MORE often", mono)
    check("the real rig's measured 96ms lands between 2 and 4 Hz",
          2.0 <= 1.0 / f(0.096) <= 4.0, "%.1f Hz" % (1.0 / f(0.096)))
    # The old fixed 10Hz against a 96ms rebuild is the regression this guards.
    check("the old fixed rate would have exceeded 90% of a core",
          (0.096 / sl.STATE_CACHE_S) * 100 > 90,
          "%.0f%% at the bare floor rate" % ((0.096 / sl.STATE_CACHE_S) * 100))

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
