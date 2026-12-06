#!/usr/bin/env python3
"""Ocean's colour ripples: a colour field that moves on its own, not with the brightness swell.

2026-09-13: Ocean's wave has always moved BRIGHTNESS across the stage while colour barely shifted
(±0.05 of the wheel, locked to the same crest), so it read as one colour breathing. The ask was
"colour ripples", and specifically the version where colour drifts independently — bright patches
and colour patches wander apart and back together, the way light and colour do on real water.

That independence is the feature, so it is what these tests pin down: a colour field that moves,
that varies across the stage, that deforms rather than sliding rigidly, and that runs on a clock
which can never lock to the swell's.

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_ocean_ripple.py
"""
import inspect
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _profile(t, n=64):
    """The colour field sampled right across the stage at one instant."""
    return [sl.ocean_hue_ripple(i / float(n - 1), t) for i in range(n)]


def _corr(a, b):
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    da = [v - ma for v in a]
    db = [v - mb for v in b]
    num = sum(x * y for x, y in zip(da, db))
    den = math.sqrt(sum(x * x for x in da) * sum(y * y for y in db))
    return num / den if den else 0.0


def main():
    print("the colour field moves, and varies across the stage")
    # If either of these is flat, there is no ripple — just a recoloured scene.
    at_x = [sl.ocean_hue_ripple(0.3, t / 10.0) for t in range(200)]
    check("colour at one spot changes over time", max(at_x) - min(at_x) > 1.0,
          "swing %.2f of the field's ±1 range" % (max(at_x) - min(at_x)))
    prof = _profile(0.0)
    check("colour differs from one end of the stage to the other",
          max(prof) - min(prof) > 0.5, "swing %.2f" % (max(prof) - min(prof)))

    print("the field is bounded, so the span constant really is the travel limit")
    # Callers multiply this by a span and rely on ±span being the true excursion.
    worst = max(abs(sl.ocean_hue_ripple(i / 97.0, t / 41.0))
                for i in range(98) for t in range(400))
    check("never leaves ±1", worst <= 1.0 + 1e-9, "peak |field| = %.4f" % worst)

    print("the clock wraps with no visible jump")
    # The loops take hue_t modulo 20.0 every frame. A field that is not periodic there would
    # snap the whole stage to a new colour once every wrap.
    err = max(abs(sl.ocean_hue_ripple(i / 31.0, 0.0) - sl.ocean_hue_ripple(i / 31.0, 20.0))
              for i in range(32))
    check("t=20 is exactly t=0", err < 1e-9, "max difference %.2e" % err)

    print("colour patches DEFORM rather than sliding across as one block")
    # This is what makes it read as water rather than a colour wipe. A rigidly translating
    # pattern would match its own earlier self perfectly at some shift; interference between two
    # components travelling opposite ways cannot.
    a = _profile(0.0, 256)
    best = 0.0
    for shift in range(256):
        b = _profile(3.0, 256)
        b = b[shift:] + b[:shift]
        best = max(best, _corr(a, b))
    check("no shift reproduces the earlier pattern", best < 0.99,
          "best match over all shifts: %.3f" % best)

    print("the colour clock can never lock to the brightness swell")
    # The two loops advance wave_t by dt/beat_s and hue_t by dt/(beat_s * OCEAN_HUE_TIME_SCALE).
    # At 1.0 they would be the same clock and colour would ride the crests again; at any whole
    # number they would re-align on a fixed cycle and stop reading as two separate things.
    ts = sl.OCEAN_HUE_TIME_SCALE
    check("the colour clock is slower than the swell", ts > 1.0, "OCEAN_HUE_TIME_SCALE = %s" % ts)
    check("and is not a whole-number ratio", abs(ts - round(ts)) > 0.05,
          "%.2f is %.2f away from the nearest integer" % (ts, abs(ts - round(ts))))

    print("drift widens the colour travel, and stays sane at the extremes")
    span0 = sl.ocean_ripple_span(0.0)
    span1 = sl.ocean_ripple_span(1.0)
    check("there is real colour travel even at zero drift", span0 > 0.02,
          "%.3f turns of the wheel (±%.0f°)" % (span0, span0 * 360))
    check("full drift travels further", span1 > span0, "%.3f -> %.3f" % (span0, span1))
    check("but not so far it leaves the chosen colour behind", span1 <= 0.25,
          "±%.0f° at full drift" % (span1 * 360))
    check("out-of-range drift is clamped, not extrapolated",
          sl.ocean_ripple_span(9.0) == span1 and sl.ocean_ripple_span(-1.0) == span0)

    print("both render paths actually use it")
    # A helper that exists but is never wired in is the failure this catches: the multi-row
    # (_depth_frame_slots) and the 1-2 row (_row_colors) paths are separate code.
    src = inspect.getsource(sl.SceneEngine._set_scene_locked)
    # 2026-09-20: the two paths no longer each assemble a hue out of ocean_hue_ripple. They call
    # the shared ocean_hue_at(), which is where the ripple is applied now -- so that they cannot
    # drift apart, and so the spatial-continuity fix lands in both at once. See
    # hil/test_ocean_continuity.py. ocean_hue_ripple itself is unchanged and still the field.
    check("the colour field is applied twice — one per render path",
          src.count("ocean_hue_at(") == 2, "found %d call sites" % src.count("ocean_hue_at("))
    check("and the shared helper is the only thing applying the ripple",
          inspect.getsource(sl.ocean_hue_at).count("ocean_hue_ripple(") == 1)
    check("the span is read from live drift in both loops",
          src.count("ocean_ripple_span(self.drift_amount)") == 2,
          "found %d" % src.count("ocean_ripple_span(self.drift_amount)"))
    check("each loop advances its own colour clock",
          src.count("beat_s * OCEAN_HUE_TIME_SCALE") == 2,
          "found %d" % src.count("beat_s * OCEAN_HUE_TIME_SCALE"))

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
