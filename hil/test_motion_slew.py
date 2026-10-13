#!/usr/bin/env python3
"""Animated scenes interpolate between frames; the ones that must land hard still do.

Why this exists. The strip workers have always ticked at 40Hz, but for the animated scenes the
per-strip slew was 0, so a worker SNAPPED to whatever the scene last wrote. With the scene loop
measured at 4Hz on the router (232ms per frame against a 25ms budget), that means 36 of every 40
frames a worker sends are byte-identical duplicates and the eye sees four discrete steps per
second — the user's "looks discrete as hell". Giving those scenes a small slew moves the
in-between frames into the worker process, on a core with headroom.

The risk is the mirror image: smoothing something that is supposed to be sharp. Strobe is a
square wave and Checkers flashes on the beat, so both must keep snapping no matter what the slew
is tuned to, and hold/preview must still land instantly. Those are the cases pinned here, along
with the "0 restores the old behaviour byte-for-byte" escape hatch.

    python3 hil/test_motion_slew.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import strip_worker as sw                                          # noqa: E402


class _Eng:
    _scene_slew_s = sl.SceneEngine._scene_slew_s
    SLEW_SCENES = sl.SceneEngine.SLEW_SCENES
    SNAP_SCENES = sl.SceneEngine.SNAP_SCENES
    STRIP_SLEW_S = sl.SceneEngine.STRIP_SLEW_S

    def __init__(self, slew=sl.SceneEngine.STRIP_MOTION_SLEW_S):
        self.strip_motion_slew_s = slew


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    e = _Eng()
    M = sl.SceneEngine.STRIP_MOTION_SLEW_S

    print("animated scenes now interpolate instead of snapping")
    for name in ("disco", "sparkle", "chase", "rainbow", "split", "fireworks"):
        check("%s eases over %.2fs" % (name, M), e._scene_slew_s(name) == M,
              "got %r" % e._scene_slew_s(name))

    print("the abrupt scenes keep their 0.5s transition, unchanged")
    for name in ("all", "off", "stage", "everywhereallatonce"):
        check("%s still eases over %.2fs" % (name, e.STRIP_SLEW_S),
              e._scene_slew_s(name) == e.STRIP_SLEW_S, "got %r" % e._scene_slew_s(name))

    print("the ones that must land hard still land hard")
    check("strobe snaps (a square wave must not get ramps)", e._scene_slew_s("strobe") == 0.0)
    check("checkers snaps (its flash is on the beat)", e._scene_slew_s("checkers") == 0.0)
    check("hold/preview snaps for every scene",
          all(e._scene_slew_s(n, instant=True) == 0.0
              for n in ("disco", "all", "strobe", "sparkle")))

    print("tuning to 0 restores the previous behaviour exactly")
    z = _Eng(slew=0.0)
    check("every animated scene snaps again",
          all(z._scene_slew_s(n) == 0.0 for n in ("disco", "sparkle", "chase", "split")))
    check("...while the abrupt scenes are untouched by the knob",
          z._scene_slew_s("all") == z.STRIP_SLEW_S)

    print("the worker's ease actually converges at the tuned value")
    # alpha = min(1, (dt/s)*3) per 25ms tick. The claim in STRIP_MOTION_SLEW_S's comment is that
    # 0.25 lands most of the way inside the ~250ms between real scene frames; assert that rather
    # than trusting the arithmetic in a comment.
    path = "/tmp/_hil_slew_bus"
    bus = sw.StripBus(path, create=True)
    try:
        bus.attach("1.2.3.4", 1)
        slot = bus.slot_of["1.2.3.4"]
        bus.set_ctl(slot, slew_s=M, entry_until=0.0, dim_until=0.0, dim_frac=1.0)
        wire, dim = {}, {}
        now, dt = 1000.0, 0.025
        out = sw._strip_worker_slew(bus, wire, dim, slot, [(0, 0, 0)], dt, now)
        steps = []
        for i in range(10):                      # ten 25ms ticks = one 250ms scene frame
            now += dt
            out = sw._strip_worker_slew(bus, wire, dim, slot, [(255, 255, 255)], dt, now)
            steps.append(out[0][0])
        check("a snap would have gone 0 -> 255 in one tick; this does not",
              steps[0] < 200, "first tick reached %d" % steps[0])
        check("it produces genuinely distinct in-between frames",
              len(set(steps)) >= 5, "%d distinct values in 10 ticks: %s" % (len(set(steps)), steps))
        check("...and still arrives within one scene frame",
              steps[-1] >= 240, "after 250ms: %d" % steps[-1])
        check("monotonic, no overshoot", all(b >= a for a, b in zip(steps, steps[1:]))
              and steps[-1] <= 255)

        # slew 0 must remain a byte-for-byte snap — this is the escape hatch's real contract.
        bus.set_ctl(slot, slew_s=0.0)
        wire.clear()
        sw._strip_worker_slew(bus, wire, dim, slot, [(0, 0, 0)], dt, now)
        out = sw._strip_worker_slew(bus, wire, dim, slot, [(255, 255, 255)], dt, now + dt)
        check("slew 0 snaps in a single tick", out == [(255, 255, 255)], "got %r" % out)
    finally:
        bus.close()
        try:
            os.unlink(path)
        except OSError:
            pass

    print("\n%d/%d passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
