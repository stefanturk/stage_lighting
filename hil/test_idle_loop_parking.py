#!/usr/bin/env python3
"""A loop with nothing to do must not wake 50 times a second.

Measured on the router 2026-09-09: at idle, _tapchase_loop cost 3.6% of a core and
_beat_light_delay_loop 5.2%, between them ~9% of one CPU spent reading a boolean and looking at an
empty deque. On this hardware a bare wake is not free — the GIL handoff is the cost, and it comes
straight out of the render loop's share (see [[render-loop-measured-2026-09-09]]).

The fix is only safe if parking cannot cost responsiveness, so that is what is pinned here:
both loops must react to real work in about a tick, not in the idle poll interval.

    python3 hil/test_idle_loop_parking.py
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-56s %s" % ("ok" if ok else "FAIL", name, detail))

    print("the idle poll is long enough to actually save the wakes")
    check("tapchase idle poll >= 0.25s", sl.TAPCHASE_IDLE_POLL_S >= 0.25,
          "%ss (was a 0.02s sleep)" % sl.TAPCHASE_IDLE_POLL_S)
    check("pulse-queue idle poll >= 0.25s", sl.BEAT_LIGHT_QUEUE_IDLE_POLL_S >= 0.25,
          "%ss (was a 0.025s wait)" % sl.BEAT_LIGHT_QUEUE_IDLE_POLL_S)

    virtual = sl.VirtualDriver(4)
    eng = sl.SceneEngine(virtual, None, sl.TapTempo())

    # ---- tapchase ----
    print("an idle tapchase loop parks, but engages a hold immediately")
    steps = []
    eng._tapchase_step = lambda: steps.append(time.monotonic())
    t = threading.Thread(target=eng._tapchase_loop, daemon=True)
    t.start()
    time.sleep(0.30)
    check("parked: no stepping while no hold is engaged", not steps,
          "%d step(s) in 300ms" % len(steps))

    t0 = time.monotonic()
    eng.tapchase_start()
    for _ in range(200):
        if steps:
            break
        time.sleep(0.005)
    latency = (steps[0] - t0) if steps else None
    check("a hold starts the sweep", bool(steps))
    check("...within a tick, not within the idle poll",
          latency is not None and latency < 0.10,
          "%.1f ms (idle poll is %.0f ms)" % ((latency or 0) * 1000,
                                              sl.TAPCHASE_IDLE_POLL_S * 1000))
    eng.tapchase_stop()
    time.sleep(0.10)
    n_after = len(steps)
    time.sleep(0.30)
    check("releasing the hold parks it again", len(steps) == n_after,
          "%d step(s) in the 300ms after release" % (len(steps) - n_after))

    # ---- pulse delay queue ----
    print("an idle pulse-delay loop parks, but applies a queued change on time")
    applied = []
    eng._strip_beat_light_now = lambda blend=None, cap=None, force=False: applied.append(time.monotonic())
    eng._beat_light_strip_lag = 0.05
    p = threading.Thread(target=eng._beat_light_delay_loop, daemon=True)
    p.start()
    time.sleep(0.30)
    check("parked: nothing applied from an empty queue", not applied,
          "%d apply/applies in 300ms" % len(applied))

    t0 = time.monotonic()
    eng._apply_strip_beat_light(blend=0.5, cap=1.0)
    for _ in range(300):
        if applied:
            break
        time.sleep(0.005)
    lag = (applied[0] - t0) if applied else None
    check("a queued change is applied", bool(applied))
    check("...at its due time, not at the idle poll",
          lag is not None and eng._beat_light_strip_lag <= lag < eng._beat_light_strip_lag + 0.10,
          "%.1f ms for a %.0f ms lag" % ((lag or 0) * 1000, eng._beat_light_strip_lag * 1000))

    print("the wake flag is set after the state it advertises")
    # tapchase_start must set _tapchase_active BEFORE _tapchase_wake, or the loop can wake,
    # read a stale False, and park again for a whole idle poll with a hold engaged.
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "..", "stage_lighting.py")).read()
    i_flag = src.index("self._tapchase_active = True")
    i_wake = src.index("self._tapchase_wake.set()")
    check("tapchase_start sets the flag before the event", i_flag < i_wake)

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
